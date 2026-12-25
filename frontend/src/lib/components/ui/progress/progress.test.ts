import { render } from 'svelte/server';
import { describe, expect, it } from 'vitest';
import Progress from './progress.svelte';

describe('Progress', () => {
	it('exposes progressbar semantics with aria values and label', () => {
		const { body } = render(Progress, { props: { value: 40, max: 100, 'aria-label': 'Uploading a.txt' } });
		expect(body).toContain('role="progressbar"');
		expect(body).toContain('aria-valuenow="40"');
		expect(body).toContain('aria-valuemax="100"');
		expect(body).toContain('aria-label="Uploading a.txt"');
	});
});
