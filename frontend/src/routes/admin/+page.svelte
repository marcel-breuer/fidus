<script lang="ts">
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import {
		buildInviteLink,
		createInvitation,
		getAdminAudit,
		getAdminAIKeySettings,
		getAdminModules,
		getAdminQuotas,
		getAdminUsage,
		getAdminUsers,
		getInvitations,
		getRegistration,
		REGISTRATION_MODES,
		revokeInvitation,
		setModuleEnabled,
		setRegistrationMode,
		setAdminQuotas,
		setAdminAIKeySettings,
		updateAdminUser,
		userChangeErrorKey,
		type AdminInvitation,
		type AdminAIKeySettings,
		type AdminModule,
		type AdminQuotas,
		type AdminUser,
		type CreatedInvitation,
		type RegistrationMode,
		type RegistrationSetting
	} from '#lib/api/admin.ts';
	import { USAGE_PERIODS, type UsagePeriod } from '#lib/api/usage.ts';
	import { formatDate } from '#lib/i18n/index.ts';
	import type { MessageKey } from '#lib/i18n/index.ts';
	import { getT } from '#lib/i18n/context.ts';
	import { Alert, AlertDescription } from '#lib/components/ui/alert/index.ts';
	import { Badge } from '#lib/components/ui/badge/index.ts';
	import { Button } from '#lib/components/ui/button/index.ts';
	import { RadioGroup, RadioGroupItem } from '#lib/components/ui/radio-group/index.ts';
	import ConfirmDialog from '#lib/components/app/ConfirmDialog.svelte';
	import { Card, CardContent, CardHeader, CardTitle } from '#lib/components/ui/card/index.ts';
	import { Input } from '#lib/components/ui/input/index.ts';
	import { Label } from '#lib/components/ui/label/index.ts';
	import * as Select from '#lib/components/ui/select/index.ts';
	import { Switch } from '#lib/components/ui/switch/index.ts';
	import * as Table from '#lib/components/ui/table/index.ts';

	const t = getT();
	let modules = $state<AdminModule[]>([]);
	let invitations = $state<AdminInvitation[]>([]);
	let created = $state<CreatedInvitation | null>(null);
	let expiresInDays = $state('7');
	let users = $state<AdminUser[]>([]);
	let userQuery = $state('');
	let userCursor = $state<string | null>(null);
	let auditEntries = $state<import('#lib/api/admin.ts').AdminAuditPage['items']>([]);
	let auditCursor = $state<string | null>(null);
	let usageRows = $state<import('#lib/api/admin.ts').AdminUsagePage['items']>([]);
	let usageCursor = $state<string | null>(null);
	let usageDays = $state<UsagePeriod>(30);
	let usageLoading = $state(true);
	let usageFailed = $state(false);
	let registration = $state<RegistrationSetting | null>(null);
	let registrationSaved = $state(false);
	let aiKeySettings = $state<AdminAIKeySettings | null>(null);
	let aiKeySettingsSaved = $state(false);
	let quotas = $state<AdminQuotas | null>(null);
	let tokenLimit = $state('');
	let transcriptionLimit = $state('');
	let quotasSaved = $state(false);
	let userError = $state<MessageKey | ''>('');
	let loading = $state(true);
	let busyKey = $state('');
	let errorMessage = $state(false);
	let copied = $state(false);
	const inviteLink = $derived(
		created ? buildInviteLink(page.url.origin, created.token) : ''
	);
	const numberFormat = $derived(new Intl.NumberFormat(page.data.locale));

	async function load() {
		loading = true;
		errorMessage = false;
		try {
			const [loadedModules, loadedInvitations, loadedUsers, loadedRegistration, loadedAudit, loadedQuotas, loadedAIKeySettings] = await Promise.all([
				getAdminModules(),
				getInvitations(),
				getAdminUsers(userQuery),
				getRegistration(),
				getAdminAudit(),
				getAdminQuotas(),
				getAdminAIKeySettings()
			]);
			modules = loadedModules;
			invitations = loadedInvitations;
			users = loadedUsers.items;
			userCursor = loadedUsers.next_cursor;
			registration = loadedRegistration;
			quotas = loadedQuotas;
			aiKeySettings = loadedAIKeySettings;
			tokenLimit = loadedQuotas.monthly_token_limit?.toString() ?? '';
			transcriptionLimit = loadedQuotas.monthly_transcription_minutes?.toString() ?? '';
			auditEntries = loadedAudit.items;
			auditCursor = loadedAudit.next_cursor;
		} catch {
			errorMessage = true;
		} finally {
			loading = false;
		}
	}

	async function searchUsers(event?: SubmitEvent) {
		event?.preventDefault();
		busyKey = 'users';
		userError = '';
		try {
			const result = await getAdminUsers(userQuery.trim());
			users = result.items;
			userCursor = result.next_cursor;
		} catch {
			userError = 'common.error';
		} finally {
			busyKey = '';
		}
	}

	async function nextUsers() {
		if (!userCursor) return;
		busyKey = 'users';
		try {
			const result = await getAdminUsers(userQuery.trim(), userCursor);
			users = result.items;
			userCursor = result.next_cursor;
		} catch {
			userError = 'common.error';
		} finally {
			busyKey = '';
		}
	}

	async function nextAudit() {
		if (!auditCursor) return;
		busyKey = 'audit';
		errorMessage = false;
		try {
			const result = await getAdminAudit(auditCursor);
			auditEntries = result.items;
			auditCursor = result.next_cursor;
		} catch {
			errorMessage = true;
		} finally {
			busyKey = '';
		}
	}

	async function loadUsage(days: UsagePeriod = usageDays, cursor?: string) {
		usageDays = days;
		usageLoading = true;
		usageFailed = false;
		try {
			const result = await getAdminUsage(days, cursor);
			usageRows = result.items;
			usageCursor = result.next_cursor;
		} catch {
			usageFailed = true;
		} finally {
			usageLoading = false;
		}
	}

	onMount(() => { void load(); void loadUsage(); });

	async function changeUser(
		user: AdminUser,
		change: { is_active?: boolean; role?: AdminUser['role'] }
	): Promise<boolean> {
		busyKey = user.id;
		userError = '';
		try {
			const updated = await updateAdminUser(user.id, change);
			users = users.map((item) => (item.id === updated.id ? updated : item));
			return true;
		} catch (error) {
			userError = userChangeErrorKey(error);
			return false;
		} finally {
			busyKey = '';
		}
	}

	function toggleActive(user: AdminUser) {
		if (user.is_active) { pendingDeactivate = user; return; }
		void changeUser(user, { is_active: true });
	}

	async function chooseMode(mode: RegistrationMode) {
		busyKey = 'registration';
		errorMessage = false;
		registrationSaved = false;
		try {
			registration = await setRegistrationMode(mode);
			registrationSaved = true;
		} catch {
			errorMessage = true;
		} finally {
			busyKey = '';
		}
	}

	async function saveQuotas(event: SubmitEvent) {
		event.preventDefault();
		busyKey = 'quotas';
		errorMessage = false;
		quotasSaved = false;
		try {
			quotas = await setAdminQuotas({
				monthly_token_limit: tokenLimit ? Number(tokenLimit) : null,
				monthly_transcription_minutes: transcriptionLimit ? Number(transcriptionLimit) : null
			});
			quotasSaved = true;
		} catch {
			errorMessage = true;
		} finally {
			busyKey = '';
		}
	}

	async function toggleAIKeySetting(key: keyof AdminAIKeySettings, enabled: boolean) {
		if (!aiKeySettings) return;
		busyKey = 'ai-key-settings';
		errorMessage = false;
		aiKeySettingsSaved = false;
		try {
			aiKeySettings = await setAdminAIKeySettings({ ...aiKeySettings, [key]: enabled });
			aiKeySettingsSaved = true;
		} catch {
			errorMessage = true;
		} finally {
			busyKey = '';
		}
	}

	async function toggleModule(module: AdminModule, enabled: boolean) {
		busyKey = module.key;
		errorMessage = false;
		try {
			const updated = await setModuleEnabled(module.key, enabled);
			modules = modules.map((item) => (item.key === updated.key ? updated : item));
		} catch {
			errorMessage = true;
		} finally {
			busyKey = '';
		}
	}

	async function addInvitation(event: SubmitEvent) {
		event.preventDefault();
		busyKey = 'create';
		errorMessage = false;
		created = null;
		try {
			created = await createInvitation(Number(expiresInDays));
			invitations = [created, ...invitations];
		} catch {
			errorMessage = true;
		} finally {
			busyKey = '';
		}
	}

	async function removeInvitation(invitation: AdminInvitation) {
		busyKey = invitation.id;
		errorMessage = false;
		try {
			await revokeInvitation(invitation.id);
			invitations = invitations.filter((item) => item.id !== invitation.id);
		} catch {
			errorMessage = true;
		} finally {
			busyKey = '';
		}
	}

	async function copyInviteLink() {
		try {
			await navigator.clipboard.writeText(inviteLink);
			copied = true;
		} catch {
			errorMessage = true;
		}
	}
	let pendingDeactivate = $state<AdminUser | null>(null);
</script>

<svelte:head><title>{t('admin.title')} · {t('app.name')}</title></svelte:head>
<div class="mx-auto grid w-[min(56rem,100%)] gap-4 [&_:is(h1,h2,h3,p,dl,ul)]:m-0">
	<h1 class="text-2xl font-semibold">{t('admin.title')}</h1>
	{#if errorMessage}
		<Alert variant="destructive">
			<AlertDescription class="text-foreground">{t('common.error')}</AlertDescription>
		</Alert>
		<div><Button type="button" variant="outline" onclick={load}>{t('common.retry')}</Button></div>
	{/if}

	<Card class="min-w-0" role="region" aria-labelledby="registration-title">
		<CardHeader>
			<CardTitle><h2 id="registration-title" class="text-lg font-semibold">{t('admin.registration.title')}</h2></CardTitle>
		</CardHeader>
		<CardContent class="gap-4">
			<p class="text-sm text-muted-foreground">{t('admin.registration.description')}</p>
			{#if loading}
				<p>{t('common.loading')}</p>
			{:else if registration}
				<RadioGroup
					value={registration.mode}
					onValueChange={(mode) => chooseMode(mode as RegistrationMode)}
					disabled={busyKey === 'registration'}
					aria-labelledby="registration-title"
					class="grid-cols-[repeat(auto-fit,minmax(11rem,1fr))] gap-3"
				>
					{#each REGISTRATION_MODES as mode (mode)}
						<Label for="registration-mode-{mode}" class="glass-control grid cursor-pointer grid-cols-[auto_1fr] items-center gap-x-2.5 gap-y-0.5 p-3 font-normal {registration.mode === mode ? 'border-primary' : ''}">
							<RadioGroupItem id="registration-mode-{mode}" value={mode} class="row-span-2 border-muted-foreground" />
							<span class="font-semibold">{t(`admin.registration.mode.${mode}`)}</span>
							<span class="col-start-2 text-sm text-muted-foreground">{t(`admin.registration.mode.${mode}.hint`)}</span>
						</Label>
					{/each}
				</RadioGroup>
				<p class="text-sm text-muted-foreground">{t('admin.registration.default', { mode: t(`admin.registration.mode.${registration.default}`) })}</p>
				<p class="text-sm text-muted-foreground" role="status">{registrationSaved ? t('admin.registration.saved') : ''}</p>
			{/if}
		</CardContent>
	</Card>

	<Card class="min-w-0" role="region" aria-labelledby="quotas-title">
		<CardHeader>
			<CardTitle><h2 id="quotas-title" class="text-lg font-semibold">{t('admin.quotas.title')}</h2></CardTitle>
		</CardHeader>
		<CardContent class="gap-4">
			<p class="text-sm text-muted-foreground">{t('admin.quotas.description')}</p>
			{#if loading}
				<p>{t('common.loading')}</p>
			{:else if quotas}
				<form class="grid gap-3 sm:grid-cols-2" onsubmit={saveQuotas}>
					<div class="grid gap-1.5">
						<Label for="monthly-token-limit">{t('admin.quotas.tokens')}</Label>
						<Input id="monthly-token-limit" type="number" min="1" step="1" bind:value={tokenLimit} />
					</div>
					<div class="grid gap-1.5">
						<Label for="monthly-transcription-limit">{t('admin.quotas.transcription')}</Label>
						<Input id="monthly-transcription-limit" type="number" min="1" step="1" bind:value={transcriptionLimit} />
					</div>
					<div class="flex flex-wrap items-center gap-3 sm:col-span-2">
						<Button type="submit" disabled={busyKey === 'quotas'}>{t('admin.quotas.save')}</Button>
						<p class="text-sm text-muted-foreground" role="status">{quotasSaved ? t('admin.quotas.saved') : ''}</p>
					</div>
				</form>
			{/if}
		</CardContent>
	</Card>

	<Card class="min-w-0" role="region" aria-labelledby="ai-key-settings-title">
		<CardHeader>
			<CardTitle><h2 id="ai-key-settings-title" class="text-lg font-semibold">{t('admin.aiKeys.title')}</h2></CardTitle>
		</CardHeader>
		<CardContent class="gap-4">
			<p class="text-sm text-muted-foreground">{t('admin.aiKeys.description')}</p>
			{#if loading}
				<p>{t('common.loading')}</p>
			{:else if aiKeySettings}
				<div class="grid gap-3">
					<div class="flex min-h-11 items-center justify-between gap-4">
						<Label for="allow-user-ai-keys" class="min-h-11 flex-1 text-sm font-normal">{t('admin.aiKeys.allowUserKeys')}</Label>
						<Switch id="allow-user-ai-keys" checked={aiKeySettings.allow_user_ai_keys} disabled={busyKey === 'ai-key-settings'} aria-label={t('admin.aiKeys.allowUserKeys')} onCheckedChange={(checked) => toggleAIKeySetting('allow_user_ai_keys', checked)} />
					</div>
					<div class="flex min-h-11 items-center justify-between gap-4">
						<Label for="allow-server-key-fallback" class="min-h-11 flex-1 text-sm font-normal">{t('admin.aiKeys.allowFallback')}</Label>
						<Switch id="allow-server-key-fallback" checked={aiKeySettings.allow_server_key_fallback} disabled={busyKey === 'ai-key-settings'} aria-label={t('admin.aiKeys.allowFallback')} onCheckedChange={(checked) => toggleAIKeySetting('allow_server_key_fallback', checked)} />
					</div>
				</div>
				<p class="text-sm text-muted-foreground" role="status">{aiKeySettingsSaved ? t('admin.aiKeys.saved') : ''}</p>
			{/if}
		</CardContent>
	</Card>

	<Card class="min-w-0" role="region" aria-labelledby="users-title">
		<CardHeader>
			<CardTitle><h2 id="users-title" class="text-lg font-semibold">{t('admin.users.title')}</h2></CardTitle>
		</CardHeader>
		<CardContent class="gap-4">
			<form class="flex flex-wrap items-end gap-3" onsubmit={searchUsers}>
				<div class="grid flex-[1_1_14rem] gap-1.5">
					<Label for="user-search" class="font-semibold">{t('admin.users.search')}</Label>
					<Input id="user-search" type="search" bind:value={userQuery} />
				</div>
				<Button type="submit" disabled={busyKey === 'users'}>{t('admin.users.searchSubmit')}</Button>
			</form>
			{#if userError}
				<Alert variant="destructive">
					<AlertDescription class="text-foreground">{t(userError)}</AlertDescription>
				</Alert>
			{/if}
			{#if loading}
				<p>{t('common.loading')}</p>
			{:else if users.length === 0}
				<p>{t('admin.users.empty')}</p>
			{:else}
				<ul class="m-0 grid list-none gap-2 p-0">
					{#each users as user (user.id)}
						{@const isSelf = user.id === page.data.user?.id}
						<li class="glass-inset flex flex-col items-stretch justify-between gap-3 rounded-2xl p-3 min-[521px]:flex-row min-[521px]:flex-wrap min-[521px]:items-center">
							<div class="grid min-w-0 gap-1">
								<span class="font-semibold [overflow-wrap:anywhere] {user.is_active ? '' : 'text-muted-foreground'}">{user.email}</span>
								<span class="flex gap-1.5">
									{#if isSelf}<Badge variant="outline">{t('admin.users.you')}</Badge>{/if}
									<Badge variant="outline" class={user.is_active ? '' : 'text-muted-foreground'}>
										{user.is_active ? t('admin.users.status.active') : t('admin.users.status.inactive')}
									</Badge>
								</span>
							</div>
							<div class="flex items-center gap-2">
								<!-- A refused change keeps the stored role: the getter always reads it back. -->
								<Select.Root
									type="single"
									bind:value={() => user.role, (role) => void changeUser(user, { role: role as AdminUser['role'] })}
									disabled={busyKey === user.id || isSelf}
								>
									<Select.Trigger aria-label={t('admin.users.role', { email: user.email })}>
										{t(`admin.users.role.${user.role}`)}
									</Select.Trigger>
									<Select.Content>
										<Select.Item value="admin" label={t('admin.users.role.admin')} />
										<Select.Item value="member" label={t('admin.users.role.member')} />
									</Select.Content>
								</Select.Root>
								<Button
									type="button"
									variant="outline"
									disabled={busyKey === user.id || (isSelf && user.is_active)}
									aria-label={t(user.is_active ? 'admin.users.deactivateLabel' : 'admin.users.reactivateLabel', { email: user.email })}
									onclick={() => toggleActive(user)}
								>
									{user.is_active ? t('admin.users.deactivate') : t('admin.users.reactivate')}
								</Button>
							</div>
						</li>
					{/each}
				</ul>
			{/if}
			{#if !loading && userCursor}
				<div><Button type="button" variant="outline" disabled={busyKey === 'users'} onclick={nextUsers}>{t('admin.users.next')}</Button></div>
			{/if}
		</CardContent>
	</Card>

	<Card class="min-w-0" role="region" aria-labelledby="usage-title" aria-busy={usageLoading}>
		<CardHeader>
			<CardTitle><h2 id="usage-title" class="text-lg font-semibold">{t('admin.usage.title')}</h2></CardTitle>
		</CardHeader>
		<CardContent class="gap-4">
			<p class="text-sm text-muted-foreground">{t('admin.usage.description')}</p>
			<div class="flex flex-wrap gap-2" role="group" aria-label={t('admin.usage.period')}>
				{#each USAGE_PERIODS as days (days)}
					<Button type="button" variant={usageDays === days ? 'default' : 'outline'} aria-pressed={usageDays === days} disabled={usageLoading} onclick={() => loadUsage(days)}>
						{t(`usage.period.${days}` as MessageKey)}
					</Button>
				{/each}
			</div>
			{#if usageFailed}
				<Alert variant="destructive">
					<AlertDescription class="text-foreground">{t('common.error')}</AlertDescription>
				</Alert>
				<div><Button type="button" variant="outline" onclick={() => loadUsage()}>{t('common.retry')}</Button></div>
			{:else if usageLoading}
				<p role="status">{t('common.loading')}</p>
			{:else if usageRows.length === 0}
				<p>{t('admin.usage.empty')}</p>
			{:else}
				<Table.Root>
					<Table.Header>
						<Table.Row>
							<Table.Head scope="col" class="text-muted-foreground">{t('admin.usage.email')}</Table.Head>
							<Table.Head scope="col" class="text-right text-muted-foreground">{t('admin.usage.chat')}</Table.Head>
							<Table.Head scope="col" class="text-right text-muted-foreground">{t('usage.metric.input_tokens')}</Table.Head>
							<Table.Head scope="col" class="text-right text-muted-foreground">{t('usage.metric.output_tokens')}</Table.Head>
							<Table.Head scope="col" class="text-right text-muted-foreground">{t('admin.usage.transcription')}</Table.Head>
							<Table.Head scope="col" class="text-right text-muted-foreground">{t('usage.metric.embedding_chunks')}</Table.Head>
							<Table.Head scope="col" class="text-right text-muted-foreground">{t('usage.metric.mcp_calls')}</Table.Head>
						</Table.Row>
					</Table.Header>
					<Table.Body>
						{#each usageRows as row (row.email)}
							<Table.Row>
								<Table.Head scope="row" class="font-normal">{row.email}</Table.Head>
								<Table.Cell class="text-right tabular-nums">{numberFormat.format(row.chat_requests)}</Table.Cell>
								<Table.Cell class="text-right tabular-nums">{numberFormat.format(row.input_tokens)}</Table.Cell>
								<Table.Cell class="text-right tabular-nums">{numberFormat.format(row.output_tokens)}</Table.Cell>
								<Table.Cell class="text-right tabular-nums">{numberFormat.format(row.transcription_seconds)}</Table.Cell>
								<Table.Cell class="text-right tabular-nums">{numberFormat.format(row.embedding_chunks)}</Table.Cell>
								<Table.Cell class="text-right tabular-nums">{numberFormat.format(row.mcp_calls)}</Table.Cell>
							</Table.Row>
						{/each}
					</Table.Body>
				</Table.Root>
				{#if usageCursor}
					<div><Button type="button" variant="outline" disabled={usageLoading} onclick={() => loadUsage(usageDays, usageCursor ?? undefined)}>{t('admin.usage.next')}</Button></div>
				{/if}
			{/if}
		</CardContent>
	</Card>

	<Card class="min-w-0" role="region" aria-labelledby="audit-title">
		<CardHeader>
			<CardTitle><h2 id="audit-title" class="text-lg font-semibold">{t('admin.audit.title')}</h2></CardTitle>
		</CardHeader>
		<CardContent class="gap-4">
			{#if loading}
				<p>{t('common.loading')}</p>
			{:else if auditEntries.length === 0}
				<p>{t('admin.audit.empty')}</p>
			{:else}
				<ul class="m-0 grid list-none gap-2 p-0">
					{#each auditEntries as entry (entry.id)}
						<li class="glass-inset grid min-w-0 gap-1.5 rounded-2xl p-3 [&>div]:flex [&>div]:flex-wrap [&>div]:items-baseline [&>div]:justify-between [&>div]:gap-x-4 [&>div]:gap-y-2 [&_span]:text-muted-foreground [&_span]:[overflow-wrap:anywhere] [&_time]:text-muted-foreground [&_time]:[overflow-wrap:anywhere]">
							<div><strong>{entry.action}</strong><span>{t('admin.audit.actor', { actor: entry.actor, user: entry.user_id })}</span></div>
							<div><span>{t('admin.audit.target', { type: entry.target_type, id: entry.target_id ?? t('admin.audit.noTarget') })}</span><time datetime={entry.created_at}>{formatDate(page.data.locale, new Date(entry.created_at))}</time></div>
						</li>
					{/each}
				</ul>
			{/if}
			{#if !loading && auditCursor}
				<div><Button type="button" variant="outline" disabled={busyKey === 'audit'} onclick={nextAudit}>{t('admin.audit.next')}</Button></div>
			{/if}
		</CardContent>
	</Card>

	<Card class="min-w-0" role="region" aria-labelledby="modules-title">
		<CardHeader>
			<CardTitle><h2 id="modules-title" class="text-lg font-semibold">{t('admin.modules.title')}</h2></CardTitle>
		</CardHeader>
		<CardContent class="gap-4">
			{#if loading}
				<p>{t('common.loading')}</p>
			{:else if modules.length === 0}
				<p>{t('admin.modules.empty')}</p>
			{:else}
				<ul class="m-0 grid list-none gap-2 p-0">
					{#each modules as module (module.key)}
						<li class="flex min-h-11 items-center justify-between gap-4">
							<Label for="module-{module.key}" class="min-h-11 flex-1 text-sm font-normal">{t(module.name_key as MessageKey)}</Label>
							<Switch
								id="module-{module.key}"
								checked={module.enabled}
								disabled={busyKey === module.key}
								aria-label={t('admin.modules.toggle', { module: t(module.name_key as MessageKey) })}
								onCheckedChange={(checked) => toggleModule(module, checked)}
							/>
						</li>
					{/each}
				</ul>
			{/if}
		</CardContent>
	</Card>

	<Card class="min-w-0" role="region" aria-labelledby="invitations-title">
		<CardHeader>
			<CardTitle><h2 id="invitations-title" class="text-lg font-semibold">{t('admin.invitations.title')}</h2></CardTitle>
		</CardHeader>
		<CardContent class="gap-4">
			<form class="grid grid-cols-1 items-end justify-start gap-3 min-[521px]:grid-cols-[minmax(8rem,12rem)_auto]" onsubmit={addInvitation}>
				<div class="grid gap-1.5">
					<Label for="invite-expiry" class="font-semibold">{t('admin.invitations.expiry')}</Label>
					<Input id="invite-expiry" type="number" min="1" max="30" required bind:value={expiresInDays} />
				</div>
				<Button type="submit" disabled={busyKey === 'create'}>{t('admin.invitations.create')}</Button>
			</form>
			{#if created}
				<div class="grid gap-2" aria-live="polite">
					<p>{t('admin.invitations.created')}</p>
					<div class="flex min-w-0 flex-wrap items-center gap-3">
						<a class="[overflow-wrap:anywhere]" href={inviteLink}>{inviteLink}</a>
						<Button type="button" variant="outline" onclick={copyInviteLink}>{copied ? t('admin.invitations.copied') : t('admin.invitations.copy')}</Button>
					</div>
				</div>
			{/if}
			<h3 class="mt-4 text-[0.95rem] font-semibold">{t('admin.invitations.active')}</h3>
			{#if loading}
				<p>{t('common.loading')}</p>
			{:else if invitations.length === 0}
				<p>{t('admin.invitations.empty')}</p>
			{:else}
				<ul class="m-0 grid list-none gap-2 p-0">
					{#each invitations as invitation (invitation.id)}
						<li class="flex items-start justify-between gap-4 min-[521px]:items-center">
							<span>{t('admin.invitations.expires', { date: formatDate(page.data.locale, new Date(invitation.expires_at)) })}</span>
							<Button type="button" variant="outline" disabled={busyKey === invitation.id} onclick={() => removeInvitation(invitation)}>{t('admin.invitations.revoke')}</Button>
						</li>
					{/each}
				</ul>
			{/if}
		</CardContent>
	</Card>
</div>

<ConfirmDialog
	open={pendingDeactivate !== null}
	title={t('admin.users.deactivate')}
	description={t('admin.users.confirmDeactivate', { email: pendingDeactivate?.email ?? '' })}
	confirmLabel={t('admin.users.deactivate')}
	cancelLabel={t('common.cancel')}
	onconfirm={() => { const item = pendingDeactivate; pendingDeactivate = null; if (item) void changeUser(item, { is_active: false }); }}
	oncancel={() => pendingDeactivate = null}
/>
