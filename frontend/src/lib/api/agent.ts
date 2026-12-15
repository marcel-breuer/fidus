import type { components } from './schema';
import { createApiClient } from './http';

export type AgentAction = components['schemas']['AgentActionOut'];
export type AgentAuditEntry = components['schemas']['AuditEntryOut'];
export type WriteMode = components['schemas']['AgentSettingsOut']['write_mode'];
export type AgentSettings = components['schemas']['AgentSettingsOut'];
export type MasterPrompt = components['schemas']['MasterPromptOut']['master_prompt'];

/** A source the assistant relied on; `ref` matches the [n] markers in the answer. */
export type SourceReference =
	| { type: 'file'; ref: number; file_name: string; node_id: string; folder_id: string | null; version: number; position: number; snippet: string }
	| { type: 'web'; ref: number; title: string; url: string }
	| { type: 'conversation'; ref: number; message_id: string; conversation_id: string; snippet: string }
	| { type: 'attachment'; ref: number; filename: string };

const api = createApiClient(fetch, '');

function assertOk(response: Response): void {
	if (!response.ok) throw new Error(`Agent request failed: ${response.status}`);
}

export async function getWriteMode(): Promise<WriteMode> {
	const { data, response } = await api.GET('/api/v1/agent/settings');
	assertOk(response);
	return (data as { write_mode: WriteMode }).write_mode;
}

export async function getAgentSettings(): Promise<AgentSettings> {
	const { data, response } = await api.GET('/api/v1/agent/settings');
	assertOk(response);
	return data as AgentSettings;
}

export async function setWriteMode(writeMode: WriteMode): Promise<WriteMode> {
	const { data, response } = await api.PUT('/api/v1/agent/settings', { body: { write_mode: writeMode } });
	assertOk(response);
	return (data as { write_mode: WriteMode }).write_mode;
}

export async function setKnowledgeAutoWrite(enabled: boolean): Promise<boolean> {
	const { data, response } = await api.PUT('/api/v1/agent/settings', { body: { knowledge_auto_write: enabled } });
	assertOk(response);
	return (data as AgentSettings).knowledge_auto_write;
}

export async function getMasterPrompt(): Promise<MasterPrompt> {
	const { data, response } = await api.GET('/api/v1/agent/master-prompt');
	assertOk(response);
	return (data as { master_prompt: MasterPrompt }).master_prompt;
}

export async function setMasterPrompt(masterPrompt: string): Promise<MasterPrompt> {
	const { data, response } = await api.PUT('/api/v1/agent/master-prompt', { body: { master_prompt: masterPrompt } });
	assertOk(response);
	return (data as { master_prompt: MasterPrompt }).master_prompt;
}

export async function resetMasterPrompt(): Promise<MasterPrompt> {
	const { data, response } = await api.POST('/api/v1/agent/master-prompt/reset');
	assertOk(response);
	return (data as { master_prompt: MasterPrompt }).master_prompt;
}

export async function listAgentAudit(): Promise<AgentAuditEntry[]> {
	const { data, response } = await api.GET('/api/v1/agent/audit');
	assertOk(response);
	return data as AgentAuditEntry[];
}

export async function listActions(conversationId: string): Promise<AgentAction[]> {
	const { data, response } = await api.GET('/api/v1/conversations/{conversation_id}/actions', {
		params: { path: { conversation_id: conversationId } }
	});
	assertOk(response);
	return data as AgentAction[];
}

export async function decideAction(id: string, approve: boolean): Promise<AgentAction> {
	const path = approve ? '/api/v1/agent/actions/{action_id}/approve' : '/api/v1/agent/actions/{action_id}/reject';
	const { data, response } = await api.POST(path, { params: { path: { action_id: id } } });
	assertOk(response);
	return data as AgentAction;
}

/** Only http(s) links may become anchors; anything else is shown as plain text. */
export function safeHref(url: string): string | null {
	try {
		const parsed = new URL(url);
		return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? parsed.href : null;
	} catch {
		return null;
	}
}

/** Persisted citations are untyped JSON; keep only well-formed entries, ordered by ref. */
export function parseSources(value: unknown): SourceReference[] {
	if (!Array.isArray(value)) return [];
	const result: SourceReference[] = [];
	for (const item of value) {
		if (!item || typeof item !== 'object' || typeof item.ref !== 'number') continue;
		if (item.type === 'web' && typeof item.url === 'string' && typeof item.title === 'string') result.push(item);
		else if (item.type === 'file' && typeof item.node_id === 'string' && typeof item.file_name === 'string') result.push(item);
		else if (item.type === 'conversation' && typeof item.conversation_id === 'string') result.push(item);
		else if (item.type === 'attachment' && typeof item.filename === 'string') result.push(item);
	}
	return result.sort((a, b) => a.ref - b.ref);
}

/** Where a file citation leads: the folder that holds the file, or the file root. */
export function fileSourceHref(source: { folder_id: string | null }): string {
	return source.folder_id ? `/files?folder=${encodeURIComponent(source.folder_id)}` : '/files';
}

const SUMMARY_PREVIEW_LENGTH = 120;

function preview(text: string): string {
	const flat = text.replace(/\s+/g, ' ').trim();
	return flat.length > SUMMARY_PREVIEW_LENGTH ? `${flat.slice(0, SUMMARY_PREVIEW_LENGTH)}…` : flat;
}

export function actionSummary(action: Pick<AgentAction, 'tool' | 'arguments'>): string {
	const args = action.arguments as Record<string, unknown>;
	if (action.tool === 'create_file' || action.tool === 'update_file') {
		const content = typeof args.content === 'string' ? preview(args.content) : '';
		const name = typeof args.name === 'string' ? args.name : '';
		return [name, content].filter(Boolean).join(': ');
	}
	if (action.tool === 'update_knowledge_page') {
		const content = typeof args.content === 'string' ? preview(args.content) : typeof args.patch === 'string' ? preview(args.patch) : '';
		const path = typeof args.path === 'string' ? args.path : '';
		return [path, content].filter(Boolean).join(': ');
	}
	if (action.tool === 'file_chat_attachments') {
		return typeof args.topic === 'string' ? args.topic : '';
	}
	const text = args.title;
	return typeof text === 'string' ? text : '';
}
