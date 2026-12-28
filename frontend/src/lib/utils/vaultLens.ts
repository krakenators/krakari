export type VaultLens = 'all' | 'for_me' | 'household' | 'private';

export interface LensFilterableRecord {
	visibility?: string | null;
	owner_user?: string | null;
	ingested_by?: string | null;
	people?: string[] | null;
	entities?: string[] | null;
}

export function nameMatchesUser(
	candidate: string | null | undefined,
	currentUser: string | null | undefined
): boolean {
	if (!candidate || !currentUser) return false;
	const c = candidate.trim().toLowerCase();
	const u = currentUser.trim().toLowerCase();
	if (!c || !u) return false;
	if (c === u) return true;

	const uLocal = u.includes('@') ? u.split('@')[0] : u;
	if (uLocal && c === uLocal) return true;

	const cTokens = c.split(/\s+/).filter(Boolean);
	const uTokens = uLocal.split(/\s+/).filter(Boolean);
	if (
		cTokens.length > 0 &&
		uTokens.length > 0 &&
		cTokens[0] === uTokens[0] &&
		cTokens[0].length >= 2 &&
		(cTokens.length === 1 || uTokens.length === 1)
	) {
		return true;
	}
	return false;
}

export function matchesVaultLens(
	item: LensFilterableRecord,
	lens: VaultLens,
	currentUser: string | null | undefined
): boolean {
	if (lens === 'all') return true;
	const vis = (item.visibility || 'household').trim().toLowerCase();
	if (lens === 'household') return vis === 'household';
	if (lens === 'private') return vis === 'private';

	// 'for_me': private records are already scoped to the current user on the server;
	// otherwise match explicit ownership or tagged people/entities.
	if (vis === 'private') return true;
	if (!currentUser || !currentUser.trim()) return true;

	if (nameMatchesUser(item.owner_user, currentUser)) return true;
	if (nameMatchesUser(item.ingested_by, currentUser)) return true;
	for (const p of item.people || []) {
		if (nameMatchesUser(p, currentUser)) return true;
	}
	for (const e of item.entities || []) {
		if (nameMatchesUser(e, currentUser)) return true;
	}
	return false;
}

export function computeActivityPollDelayMs(opts: {
	activeCount: number;
	consecutiveIdlePolls: number;
}): number {
	if (opts.activeCount > 0) return 3000;
	const idle = Math.max(0, Math.floor(opts.consecutiveIdlePolls));
	if (idle <= 1) return 15_000;
	if (idle <= 3) return 30_000;
	if (idle <= 5) return 60_000;
	return 120_000;
}

export function buildVaultRedirectUrl(
	tab: 'timeline' | 'library',
	searchParams?: URLSearchParams | null
): string {
	const next = new URLSearchParams();
	next.set('tab', tab);
	if (searchParams) {
		const q = searchParams.get('q') || searchParams.get('search') || searchParams.get('entity');
		if (q && q.trim()) next.set('q', q.trim());
		const doc = searchParams.get('doc');
		if (doc && doc.trim()) next.set('doc', doc.trim());
		const lens = searchParams.get('lens');
		if (lens === 'for_me' || lens === 'household' || lens === 'private' || lens === 'all') {
			next.set('lens', lens);
		}
	}
	return `/vault?${next.toString()}`;
}
