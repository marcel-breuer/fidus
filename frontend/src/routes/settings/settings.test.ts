import { render } from 'svelte/server';
import { describe, expect, it } from 'vitest';
import { translate, type Locale } from '#lib/i18n/index.ts';
import Harness from './SettingsHarness.test.svelte';

const html = (locale: Locale) => render(Harness, { props: { locale } }).body;

describe('settings page', () => {
	it('keeps the master prompt and both write policies on the settings page', () => {
		const out = html('en');
		expect(out).toContain(translate('en', 'settings.masterPromptTitle'));
		expect(out).toContain(translate('en', 'settings.writeModeTitle'));
		expect(out).toContain(translate('en', 'settings.knowledgeAutoWriteTitle'));
		expect(out).toContain('id="master-prompt"');
		expect(out).toContain('id="knowledge-auto-write"');
	});

	it('associates the knowledge auto-write switch with a German label', () => {
		const out = html('de');
		expect(out).toMatch(/<label[^>]*for="knowledge-auto-write"/);
		expect(out).toContain(translate('de', 'settings.knowledgeAutoWriteLabel'));
	});
});
