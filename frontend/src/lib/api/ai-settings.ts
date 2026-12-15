import type { components } from './schema';
import { createApiClient } from './http';

export type AISettings = components['schemas']['AISettingsOut'];
export type AIProvider = components['schemas']['AIProvider'];
export type AIFunction = components['schemas']['AIFunction'];
export type FunctionSettings = components['schemas']['FunctionSettingsOut'];
export type ConnectionTest = components['schemas']['ConnectionTestOut'];

function assertOk(response: Response): void {
	if (!response.ok) throw new Error(`AI settings request failed: ${response.status}`);
}

export function createAISettingsApi(fetchImpl: typeof fetch = fetch, baseUrl = '') {
	const api = createApiClient(fetchImpl, baseUrl);
	return {
		async getAISettings(): Promise<AISettings> {
			const { data, response } = await api.GET('/api/v1/ai-settings');
			assertOk(response);
			return data as AISettings;
		},
		async saveAIKey(provider: AIProvider, apiKey: string): Promise<void> {
			const { response } = await api.PUT('/api/v1/ai-settings/keys/{provider}', {
				params: { path: { provider } },
				body: { api_key: apiKey }
			});
			assertOk(response);
		},
		async deleteAIKey(provider: AIProvider): Promise<void> {
			const { response } = await api.DELETE('/api/v1/ai-settings/keys/{provider}', {
				params: { path: { provider } }
			});
			assertOk(response);
		},
		async saveAIFunction(
			fn: AIFunction,
			settings: Pick<FunctionSettings, 'provider' | 'model' | 'enabled'>
		): Promise<FunctionSettings> {
			const { data, response } = await api.PUT('/api/v1/ai-settings/functions/{function}', {
				params: { path: { function: fn } },
				body: { provider: settings.provider, model: settings.model, enabled: settings.enabled }
			});
			assertOk(response);
			return data as FunctionSettings;
		},
		async resetAIFunction(fn: AIFunction): Promise<FunctionSettings> {
			const { data, response } = await api.DELETE('/api/v1/ai-settings/functions/{function}', {
				params: { path: { function: fn } }
			});
			assertOk(response);
			return data as FunctionSettings;
		},
		async testAIConnection(fn: AIFunction): Promise<ConnectionTest> {
			const { data, response } = await api.POST('/api/v1/ai-settings/test-connection/{function}', {
				params: { path: { function: fn } }
			});
			assertOk(response);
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
