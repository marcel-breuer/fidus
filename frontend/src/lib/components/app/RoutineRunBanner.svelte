<script lang="ts">
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import {
		dismissRoutineNotification,
		formatRoutineDate,
		getRoutineNotifications,
		parseRoutineNotificationPayload,
		type RoutineNotification
	} from '#lib/api/routines.ts';
	import { getT } from '#lib/i18n/context.ts';
	import { Alert } from '#lib/components/ui/alert/index.ts';
	import { Button } from '#lib/components/ui/button/index.ts';

	let { enabled }: { enabled: boolean } = $props();
	const t = getT();
	let active = $state<RoutineNotification[]>([]);
	let error = $state(false);

	onMount(() => {
		if (!enabled) return;
		let source: EventSource | undefined;
		let retryTimer: ReturnType<typeof setTimeout> | undefined;
		let delay = 1000;
		let disposed = false;

		const connect = () => {
			if (disposed) return;
			source = new EventSource('/api/v1/routines/stream');
			source.addEventListener('routines', (event) => {
				active = parseRoutineNotificationPayload((event as MessageEvent<string>).data);
				error = false;
				delay = 1000;
			});
			source.onerror = () => {
				source?.close();
				if (!disposed && !retryTimer) {
					retryTimer = setTimeout(() => {
						retryTimer = undefined;
						delay = Math.min(delay * 2, 30000);
						connect();
					}, delay);
				}
			};
		};

		void getRoutineNotifications().then((items) => { active = items; }).catch(() => { error = true; });
		connect();
		return () => {
			disposed = true;
			source?.close();
			if (retryTimer) clearTimeout(retryTimer);
		};
	});

	async function dismiss(id: string) {
		try {
			await dismissRoutineNotification(id);
			active = active.filter((item) => item.id !== id);
		} catch {
			error = true;
		}
	}
</script>

{#if enabled && (active.length > 0 || error)}
	<Alert class="mb-3 gap-2" role="status" aria-live="polite" aria-label={t('routines.banner')}>
		{#if error}<p>{t('routines.bannerError')}</p>{/if}
		{#if active.length > 0}
			<h2 class="m-0 text-base font-bold">{t('routines.banner')}</h2>
			<ul class="m-0 grid list-none gap-2 p-0">
				{#each active as item (item.id)}
					<li class="flex flex-wrap items-center justify-between gap-2">
						<span class="[overflow-wrap:anywhere]">{item.routine_name} · {formatRoutineDate(item.finished_at, page.data.locale, Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC')}</span>
						<div class="flex flex-wrap gap-2">
							<a class="glass-control inline-flex min-h-11 items-center rounded-md px-3 text-sm font-medium" href={`/chat/${encodeURIComponent(item.conversation_id)}`}>{t('routines.openConversation')}</a>
							<Button variant="outline" onclick={() => dismiss(item.id)}>{t('routines.dismiss')}</Button>
						</div>
					</li>
				{/each}
			</ul>
		{/if}
	</Alert>
{/if}
