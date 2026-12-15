import type { components } from './schema';
import { createApiClient } from './http';

export type AISettings = components['schemas']['AISettingsOut'];
export type AIProvider = components['schemas']['AIProvider'];
export type AIFunction = components['schemas']['AIFunction'];
export type FunctionSettings = components['schemas']['FunctionSettingsOut'];
export type ConnectionTest = components['schemas']['ConnectionTestOut'];

export class AISettingsApiError extends Error {
	constructor(readonly status: number, readonly code: string | null) {
		super(`AI settings request failed: ${status}`);
		this.name = 'AISettingsApiError';
	}
}

function assertOk(response: Response, body?: unknown): void {
	if (response.ok) return;
	const detail = typeof body === 'object' && body !== null && 'detail' in body ? body.detail : null;
	throw new AISettingsApiError(response.status, typeof detail === 'string' ? detail : null);
}

export function createAISettingsApi(fetchImpl: typeof fetch = fetch, baseUrl = '') {
	const api = createApiClient(fetchImpl, baseUrl);
	return {
		async getAISettings(): Promise<AISettings> {
			const { data, error, response } = await api.GET('/api/v1/ai-settings');
			assertOk(response, error);
			return data as AISettings;
		},
		async saveAIKey(provider: AIProvider, apiKey: string): Promise<void> {
			const { error, response } = await api.PUT('/api/v1/ai-settings/keys/{provider}', {
				params: { path: { provider } },
				body: { api_key: apiKey }
			});
			assertOk(response, error);
		},
		async deleteAIKey(provider: AIProvider): Promise<void> {
			const { error, response } = await api.DELETE('/api/v1/ai-settings/keys/{provider}', {
				params: { path: { provider } }
			});
			assertOk(response, error);
		},
		async saveAIFunction(
			fn: AIFunction,
			settings: Pick<FunctionSettings, 'provider' | 'model' | 'enabled'>
		): Promise<FunctionSettings> {
			const { data, error, response } = await api.PUT('/api/v1/ai-settings/functions/{function}', {
				params: { path: { function: fn } },
				body: { provider: settings.provider, model: settings.model, enabled: settings.enabled }
			});
			assertOk(response, error);
			return data as FunctionSettings;
		},
		async resetAIFunction(fn: AIFunction): Promise<FunctionSettings> {
			const { data, error, response } = await api.DELETE('/api/v1/ai-settings/functions/{function}', {
				params: { path: { function: fn } }
			});
			assertOk(response, error);
			return data as FunctionSettings;
		},
		async testAIConnection(fn: AIFunction): Promise<ConnectionTest> {
			const { data, error, response } = await api.POST('/api/v1/ai-settings/test-connection/{function}', {
				params: { path: { function: fn } }
			});
			assertOk(response, error);
			return data as ConnectionTest;
		}
	};
}

const defaultApi = createAISettingsApi();
export const getAISettings = defaultApi.getAISettings;
export const saveAIKey = defaultApi.saveAIKey;
export const deleteAIKey = defaultApi.deleteAIKey;
export const saveAIFunction = defaultApi.saveAIFunction;
export const resetAIFunction = defaultApi.resetAIFunction;
export const testAIConnection = defaultApi.testAIConnection;
