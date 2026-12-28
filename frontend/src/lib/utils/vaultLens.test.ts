import { describe, expect, it } from 'vitest';
import { getWritableCircles } from './circles';
import {
	buildVaultRedirectUrl,
	computeActivityPollDelayMs,
	matchesVaultLens,
	nameMatchesUser
} from './vaultLens';

describe('vaultLens filtering', () => {
	it('matches usernames case-insensitively and by first token without false positives', () => {
		expect(nameMatchesUser('Alex', 'alex')).toBe(true);
		expect(nameMatchesUser('Alex Taylor', 'alex')).toBe(true);
		expect(nameMatchesUser('Alex', 'alex@example.com')).toBe(true);
		expect(nameMatchesUser('Alex Jones', 'Alex Taylor')).toBe(false);
		expect(nameMatchesUser('Sam', 'alex')).toBe(false);
	});

	it('filters records accurately across all, for_me, household, and private lenses', () => {
		const sharedMine = {
			visibility: 'household',
			owner_user: 'Alex',
			people: ['Alex'],
			entities: ['Civic']
		};
		const sharedPartner = {
			visibility: 'household',
			owner_user: 'Sam',
			people: ['Sam'],
			entities: ['Dental Clinic']
		};
		const privateMine = {
			visibility: 'private',
			owner_user: 'Alex',
			people: [],
			entities: []
		};

		expect(matchesVaultLens(sharedPartner, 'all', 'Alex')).toBe(true);
		expect(matchesVaultLens(sharedMine, 'for_me', 'Alex')).toBe(true);
		expect(matchesVaultLens(privateMine, 'for_me', 'Alex')).toBe(true);
		expect(matchesVaultLens(sharedPartner, 'for_me', 'Alex')).toBe(false);

		expect(matchesVaultLens(sharedMine, 'household', 'Alex')).toBe(true);
		expect(matchesVaultLens(privateMine, 'household', 'Alex')).toBe(false);

		expect(matchesVaultLens(privateMine, 'private', 'Alex')).toBe(true);
		expect(matchesVaultLens(sharedMine, 'private', 'Alex')).toBe(false);
	});

	it('builds canonical Vault redirect URLs while preserving safe search params', () => {
		expect(buildVaultRedirectUrl('timeline')).toBe('/vault?tab=timeline');
		const params = new URLSearchParams({ q: 'dentist', lens: 'for_me', ignored: '1' });
		expect(buildVaultRedirectUrl('library', params)).toBe(
			'/vault?tab=library&q=dentist&lens=for_me'
		);
	});
});

describe('adaptive queue activity polling', () => {
	it('polls fast when uploads are active and backs off progressively when idle', () => {
		expect(computeActivityPollDelayMs({ activeCount: 2, consecutiveIdlePolls: 10 })).toBe(3000);
		expect(computeActivityPollDelayMs({ activeCount: 0, consecutiveIdlePolls: 0 })).toBe(15_000);
		expect(computeActivityPollDelayMs({ activeCount: 0, consecutiveIdlePolls: 2 })).toBe(30_000);
		expect(computeActivityPollDelayMs({ activeCount: 0, consecutiveIdlePolls: 4 })).toBe(60_000);
		expect(computeActivityPollDelayMs({ activeCount: 0, consecutiveIdlePolls: 6 })).toBe(120_000);
	});
});

describe('getWritableCircles', () => {
	it('always includes household, private, and member circles; admins see all', () => {
		const all = ['household', 'parents', 'private', 'finance'];
		expect(getWritableCircles(all, ['household'], false)).toEqual(['household', 'private']);
		expect(getWritableCircles(all, ['household', 'parents'], false)).toEqual([
			'household',
			'parents',
			'private'
		]);
		expect(getWritableCircles(all, ['household'], true)).toEqual(all);
	});
});
