/** Shared circle-filtering and category constants so routes stay consistent. */

export const DOCUMENT_CATEGORIES = [
	'medical',
	'dental',
	'pet',
	'home',
	'car',
	'finance',
	'travel',
	'school',
	'general'
] as const;

export function getWritableCircles(
	availableCircles: string[],
	userCircles: string[],
	isAdmin = false
): string[] {
	return availableCircles.filter(
		(c) => isAdmin || c === 'household' || c === 'private' || userCircles.includes(c)
	);
}
