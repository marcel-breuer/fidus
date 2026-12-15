import { createApiClient } from './http';

export type RoutineScheduleType = 'daily' | 'weekly' | 'weekdays' | 'cron';
export type RoutineStatus = 'queued' | 'running' | 'completed' | 'skipped' | 'failed';
export type RoutineRun = {
	id: string;
	run_kind: 'scheduled' | 'manual';
	scheduled_for: string;
	status: RoutineStatus;
	skip_reason: string | null;
	conversation_id: string | null;
	started_at: string | null;
	finished_at: string | null;
	created_at: string;
};
export type Routine = {
	id: string;
	name: string;
	prompt: string;
	schedule_type: RoutineScheduleType;
	schedule_time: string | null;
	weekday: number | null;
	cron_expression: string | null;
	timezone: string;
	enabled: boolean;
	web_search: boolean;
	next_run_at: string | null;
	last_run_at: string | null;
	last_status: RoutineStatus | null;
	created_at: string;
	updated_at: string;
	runs: RoutineRun[];
};
export type RoutineTemplate = {
	id: string;
	name_key: string;
	prompt: string;
	web_search: boolean;
};
export type RoutineInput = {
	name: string;
	prompt: string;
	schedule_type: RoutineScheduleType;
	schedule_time: string | null;
	weekday: number | null;
	cron_expression: string | null;
	timezone: string;
	web_search: boolean;
	enabled?: boolean;
};
export type RoutineNotification = {
	id: string;
	routine_id: string;
	routine_name: string;
	conversation_id: string;
	finished_at: string;
};

const api = createApiClient(fetch, '') as unknown as {
	GET: (path: string, options?: object) => Promise<{ data?: unknown; response: Response }>;
	POST: (path: string, options?: object) => Promise<{ data?: unknown; response: Response }>;
	PATCH: (path: string, options?: object) => Promise<{ data?: unknown; response: Response }>;
	DELETE: (path: string, options?: object) => Promise<{ response: Response }>;
};

function assertOk(response: Response): void {
	if (!response.ok) throw new Error(`Routine request failed: ${response.status}`);
}

export async function getRoutines(): Promise<Routine[]> {
	const { data, response } = await api.GET('/api/v1/routines');
	assertOk(response);
	return data as Routine[];
}

export async function getRoutineTemplates(): Promise<RoutineTemplate[]> {
	const { data, response } = await api.GET('/api/v1/routines/templates');
	assertOk(response);
	return data as RoutineTemplate[];
}

export async function createRoutine(input: RoutineInput): Promise<Routine> {
	const { data, response } = await api.POST('/api/v1/routines', { body: input });
	assertOk(response);
	return data as Routine;
}

export async function updateRoutine(id: string, input: Partial<RoutineInput>): Promise<Routine> {
	const { data, response } = await api.PATCH(`/api/v1/routines/${encodeURIComponent(id)}`, { body: input });
	assertOk(response);
	return data as Routine;
}

export async function deleteRoutine(id: string): Promise<void> {
	const { response } = await api.DELETE(`/api/v1/routines/${encodeURIComponent(id)}`);
	assertOk(response);
}

export async function runRoutineNow(id: string): Promise<{ id: string; routine_id: string; status: 'queued' }> {
	const { data, response } = await api.POST(`/api/v1/routines/${encodeURIComponent(id)}/run-now`);
	assertOk(response);
	return data as { id: string; routine_id: string; status: 'queued' };
}

export async function getRoutineNotifications(): Promise<RoutineNotification[]> {
	const { data, response } = await api.GET('/api/v1/routines/notifications');
	assertOk(response);
	return data as RoutineNotification[];
}

export async function dismissRoutineNotification(id: string): Promise<void> {
	const { response } = await api.POST(`/api/v1/routines/runs/${encodeURIComponent(id)}/dismiss`);
	assertOk(response);
}

export function parseRoutineNotificationPayload(payload: string): RoutineNotification[] {
	try {
		const value: unknown = JSON.parse(payload);
		return Array.isArray(value) ? value.filter(isRoutineNotification) : [];
	} catch {
		return [];
	}
}

function isRoutineNotification(value: unknown): value is RoutineNotification {
	if (!value || typeof value !== 'object') return false;
	const item = value as Record<string, unknown>;
	return (
		typeof item.id === 'string' &&
		typeof item.routine_id === 'string' &&
		typeof item.routine_name === 'string' &&
		typeof item.conversation_id === 'string' &&
		typeof item.finished_at === 'string'
	);
}

export function formatRoutineDate(value: string | null, locale: string, timezone: string): string {
	if (!value) return '';
	const date = new Date(value);
	if (Number.isNaN(date.getTime())) return '';
	return new Intl.DateTimeFormat(locale, {
		dateStyle: 'medium',
		timeStyle: 'short',
		timeZone: timezone
	}).format(date);
}
