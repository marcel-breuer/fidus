import { describe, expect, it } from 'vitest';
import { formatRoutineDate, parseRoutineNotificationPayload } from './routines';

describe('routine notifications', () => {
	it('accepts only valid owner-visible conversation notices', () => {
		expect(parseRoutineNotificationPayload('not json')).toEqual([]);
		expect(parseRoutineNotificationPayload(JSON.stringify([
			{
				id: 'run-1',
				routine_id: 'routine-1',
				routine_name: 'Morning',
				conversation_id: 'conversation-1',
				finished_at: '2026-12-15T07:00:00Z'
			},
			{ id: 'missing-conversation' }
		]))).toEqual([
			{
				id: 'run-1',
				routine_id: 'routine-1',
				routine_name: 'Morning',
				conversation_id: 'conversation-1',
				finished_at: '2026-12-15T07:00:00Z'
			}
		]);
	});

	it('formats run times in the routine time zone', () => {
		expect(formatRoutineDate('2026-12-15T07:00:00Z', 'en', 'Europe/Berlin')).toContain('8:00');
		expect(formatRoutineDate(null, 'en', 'UTC')).toBe('');
	});
});
