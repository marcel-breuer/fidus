import { render } from 'svelte/server';
import { describe, expect, it } from 'vitest';
import type { ModuleEntry } from '#lib/api/types.ts';
import { translate, type Locale } from '#lib/i18n/index.ts';
import Harness from './SidebarHarness.test.svelte';

const modules: ModuleEntry[] = [
	{ key: 'chat', name_key: 'modules.chat', icon: 'chat', route: '/chat', scopes: ['chat:use'] },
	{ key: 'files', name_key: 'modules.files', icon: 'files', route: '/files', scopes: [] },
	{ key: 'tasks', name_key: 'modules.tasks', icon: 'tasks', route: '/tasks', scopes: [] },
	{ key: 'routines', name_key: 'modules.routines', icon: 'routines', route: '/routines', scopes: ['chat:use'] }
];

const html = (locale: Locale, list: ModuleEntry[], current = '') =>
	render(Harness, { props: { locale, modules: list, current } }).body;

describe('Sidebar', () => {
	it('renders one link per module from the API list, in order', () => {
		const out = html('en', modules);
		const labels = [...out.matchAll(/data-module="(\w+)"[^>]*>.*?<span>([^<]+)<\/span>/gs)];
		expect(labels.map((m) => [m[1], m[2]])).toEqual([
			['chat', 'Chat'],
			['files', 'Files'],
			['tasks', 'Tasks'],
			['routines', 'Routines']
		]);
		expect(out).toContain('href="/chat"');
		expect(out).toContain('href="/routines"');
	});

	it('translates module names into German', () => {
		expect(html('de', modules)).toContain('Aufgaben');
		expect(html('de', modules)).toContain('Routinen');
	});

	it('marks the current module', () => {
		expect(html('en', modules, '/files')).toMatch(/href="\/files"[^>]*aria-current="page"|aria-current="page"[^>]*href="\/files"/);
	});

	it('shows the empty state without modules', () => {
		expect(html('en', [])).toContain(translate('en', 'nav.empty'));
	});

	it('exposes a labelled navigation landmark', () => {
		expect(html('de', modules)).toContain(`aria-label="${translate('de', 'nav.primary')}"`);
	});

	it('links to the access token settings in both languages', () => {
		expect(html('en', modules)).toContain('href="/settings/tokens"');
		expect(html('de', [])).toContain('Zugriffstokens');
		expect(html('en', modules, '/settings/tokens')).toMatch(/href="\/settings\/tokens"[^>]*aria-current="page"|aria-current="page"[^>]*href="\/settings\/tokens"/);
	});

	it('links to assistant settings in both languages', () => {
		expect(html('en', modules)).toContain('href="/settings"');
		expect(html('en', modules)).toContain(translate('en', 'nav.settings'));
		expect(html('de', [])).toContain(translate('de', 'nav.settings'));
		expect(html('en', modules, '/settings')).toMatch(/href="\/settings"[^>]*aria-current="page"|aria-current="page"[^>]*href="\/settings"/);
	});

	it('links to the usage page in both languages', () => {
		expect(html('en', modules)).toContain('href="/settings/usage"');
		expect(html('de', [])).toContain('Nutzung');
		expect(html('en', modules, '/settings/usage')).toMatch(/href="\/settings\/usage"[^>]*aria-current="page"|aria-current="page"[^>]*href="\/settings\/usage"/);
	});

	it('shows the admin entry only when the user is an admin', () => {
		expect(render(Harness, { props: { locale: 'en', modules, current: '', admin: false } }).body).not.toContain('href="/admin"');
		const admin = render(Harness, { props: { locale: 'en', modules, current: '', admin: true } }).body;
		expect(admin).toContain('href="/admin"');
		expect(admin).toContain('Administration');
	});
});
