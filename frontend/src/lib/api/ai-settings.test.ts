import { describe, expect, it, vi } from 'vitest';
import { LOCALES, messages, type MessageKey } from '#lib/i18n/index.ts';
import { createAISettingsApi } from './ai-settings.ts';

const functions = ['chat', 'vision', 'summary', 'embedding', 'transcription', 'speech', 'web_search'] as const;
const providers = ['openai', 'openrouter'] as const;
const connectionErrors = [
	'KEY_NOT_CONFIGURED',
	'PROVIDER_NOT_ALLOWED',
	'INVALID_API_KEY',
	'MODEL_UNAVAILABLE',
	'CONNECTION_FAILED'
] as const;

function settingsFixture() {
	return {
		functions: Object.fromEntries(functions.map((key) => [key, {
			provider: 'openai', model: `default-${key}`, default_provider: 'openai', default_model: `default-${key}`,
			enabled: key === 'web_search' ? true : null
		}])),
		providers: { openai: { has_key: false }, openrouter: { has_key: true } }
	};
}

describe('AI settings API', () => {
	it('loads defaults and key presence without returning a key value', async () => {
		const payload = settingsFixture();
		const requests: Request[] = [];
		const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
			requests.push(new Request(input, init));
			return Response.json(payload);
		});
		const api = createAISettingsApi(fetchMock as typeof fetch, 'https://api.test');

		const result = await api.getAISettings();

		expect(result.functions.chat.default_model).toBe('default-chat');
		expect(result.providers.openrouter.has_key).toBe(true);
		expect(JSON.stringify(result)).not.toContain('secret');
		expect(requests[0].url).toBe('https://api.test/api/v1/ai-settings');
	});

	it('saves and deletes write-only keys and saves or resets function settings', async () => {
		const requests: Request[] = [];
		const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
			const request = new Request(input, init);
			requests.push(request);
			if (request.method === 'DELETE' && request.url.includes('/keys/')) return new Response(null, { status: 204 });
			return Response.json({ provider: 'openai', model: 'gpt-default', default_provider: 'openai', default_model: 'gpt-default', enabled: null });
		});
		const api = createAISettingsApi(fetchMock as typeof fetch, 'https://api.test');

		await expect(api.saveAIKey('openai', 'private-key-value')).resolves.toBeUndefined();
		await api.deleteAIKey('openai');
		await api.saveAIFunction('chat', { provider: 'openai', model: 'gpt-default', enabled: null });
		await api.resetAIFunction('chat');

		expect(requests.map(({ method, url }) => [method, new URL(url).pathname])).toEqual([
			['PUT', '/api/v1/ai-settings/keys/openai'],
			['DELETE', '/api/v1/ai-settings/keys/openai'],
			['PUT', '/api/v1/ai-settings/functions/chat'],
			['DELETE', '/api/v1/ai-settings/functions/chat']
		]);
		expect(await requests[0].clone().json()).toEqual({ api_key: 'private-key-value' });
		expect(await requests[2].clone().json()).toEqual({ provider: 'openai', model: 'gpt-default', enabled: null });
	});

	it('returns success and every typed connection error unchanged', async () => {
		let result: { ok: boolean; error?: string | null } = { ok: true, error: null };
		const fetchMock = vi.fn(async () => Response.json(result));
		const api = createAISettingsApi(fetchMock as typeof fetch, 'https://api.test');

		expect(await api.testAIConnection('chat')).toEqual({ ok: true, error: null });
		for (const error of connectionErrors) {
			result = { ok: false, error };
			expect(await api.testAIConnection('chat')).toEqual({ ok: false, error });
		}
	});

	it('rejects failed writes so the profile can show its error state', async () => {
		const fetchMock = vi.fn(async () => Response.json({ detail: 'invalid setting' }, { status: 422 }));
		const api = createAISettingsApi(fetchMock as typeof fetch, 'https://api.test');

		await expect(api.saveAIKey('openai', 'test-key-not-real')).rejects.toThrow('422');
		await expect(api.saveAIFunction('chat', { provider: 'openai', model: '', enabled: null })).rejects.toThrow('422');
	});

	it('has German and English labels for every provider, function, and test result', () => {
		const keys: MessageKey[] = [
			'aiSettings.title', 'aiSettings.intro', 'aiSettings.keysTitle', 'aiSettings.functionsTitle',
			'aiSettings.keySaved', 'aiSettings.keyPlaceholder', 'aiSettings.saveKey', 'aiSettings.replaceKey',
			'aiSettings.deleteKey', 'aiSettings.deleteKeyConfirm', 'aiSettings.providerLabel', 'aiSettings.modelLabel',
			'aiSettings.embeddingWarning', 'aiSettings.noKeyForProvider', 'aiSettings.serverFallbackHint',
			'aiSettings.saveFunction', 'aiSettings.resetFunction', 'aiSettings.testFunction', 'aiSettings.testSuccess',
			...providers.map((provider): MessageKey => `aiSettings.provider.${provider}`),
			...functions.map((fn): MessageKey => `aiSettings.function.${fn}`),
			...connectionErrors.map((error): MessageKey => `aiSettings.testError.${error}`)
		];
		for (const locale of LOCALES) for (const key of keys) expect(messages[locale][key]).toBeTruthy();
	});
});
