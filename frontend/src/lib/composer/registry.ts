import type { ChatTuning, EntityItem } from '$lib/api/types';
import type { ComposerActionDefinition, ComposerActionOption, ComposerMode, ComposerPill } from './types';

export const DESTINATION_OPTIONS: ComposerActionOption[] = [
	{ label: 'Household Record', value: 'household', hint: 'Default family timeline & search' },
	{ label: 'Store Circular / Deals', value: 'kitchen_deals', hint: 'Auto-expiring weekly deals (isolated)' },
	{ label: 'Kitchen Recipe', value: 'kitchen', hint: 'Isolated Recipe Vault (no household clutter)' }
];

export const CATEGORY_OPTIONS: ComposerActionOption[] = [
	{ label: 'Medical', value: 'medical', hint: 'Doctors, prescriptions, labs' },
	{ label: 'Pet / Vet', value: 'pet', hint: 'Vet visits, vaccines, grooming' },
	{ label: 'Home', value: 'home', hint: 'HVAC, appliances, repairs' },
	{ label: 'Car', value: 'car', hint: 'Maintenance, tires, insurance' },
	{ label: 'Finance', value: 'finance', hint: 'Taxes, warranties, bills' },
	{ label: 'Travel', value: 'travel', hint: 'Flights, trips, passports' }
];

export const RESPONSE_STYLE_OPTIONS: ComposerActionOption[] = [
	{ label: 'Concise Summary', value: 'concise', hint: 'Brief 2-4 bullets' },
	{ label: 'Timeline View', value: 'timeline', hint: 'Ordered by exact dates' },
	{ label: 'Exact Quotes & Costs', value: 'quotes_and_costs', hint: 'Figures, totals, dosages' },
	{ label: 'Deep Search', value: 'deep_search', hint: 'More tool rounds across records' }
];

/**
 * Extensible Gemini-style '+' composer action registry.
 * Future capabilities (Vision OCR photo scan, Voice dictation, Local-Only mode)
 * register here without rewriting OmniComposer.svelte.
 */
export function getComposerActions(
	mode: ComposerMode,
	entities: EntityItem[]
): ComposerActionDefinition[] {
	const entityOptions: ComposerActionOption[] = [...entities]
		.sort((a, b) => {
			if (a.is_core !== b.is_core) return a.is_core ? -1 : 1;
			return a.canonical_name.localeCompare(b.canonical_name);
		})
		.map((e) => ({
			label: e.canonical_name,
			value: e.canonical_name,
			hint: e.entity_type,
			isCore: e.is_core
		}));

	const all: ComposerActionDefinition[] = [
		{
			id: 'photo',
			label: 'Attach Photo / Scan',
			description: 'Camera or photo of receipt, paint can, or label (Vision OCR)',
			modes: ['ask', 'note']
		},
		{
			id: 'file',
			label: 'Attach File',
			description: 'PDF, text, or email (.eml) saved to Garage',
			modes: ['ask', 'note']
		},
		{
			id: 'destination',
			label: 'Destination',
			description: 'Route an upload or note to a specific workspace',
			modes: ['ask', 'note'],
			multi: false,
			options: DESTINATION_OPTIONS
		},
		{
			id: 'verbatim',
			label: 'Save Verbatim',
			description: 'Save text directly without conversational follow-up',
			modes: ['ask']
		},
		{
			id: 'private',
			label: 'Private (Only Me)',
			description: 'Keep saved note or file visible only to your profile',
			modes: ['ask', 'note']
		},
		{
			id: 'date',
			label: 'Set Note Date',
			description: 'Override date for back-dated notes or receipts',
			modes: ['ask', 'note'],
			multi: false
		},
		{
			id: 'entity',
			label: 'Focus Entity',
			description: 'Scope to a person, pet, vehicle, or home asset',
			modes: ['ask', 'note'],
			multi: true,
			options: entityOptions
		},
		{
			id: 'category',
			label: 'Focus Category',
			description: 'Bias search or capture to a household domain',
			modes: ['ask', 'note'],
			multi: false,
			options: CATEGORY_OPTIONS
		},
		{
			id: 'style',
			label: 'Response Style',
			description: 'Steer how Family Brain formats its answer',
			modes: ['ask'],
			multi: false,
			options: RESPONSE_STYLE_OPTIONS
		}
	];

	return all.filter((action) => action.modes.includes(mode));
}

export function buildTuningFromPills(pills: ComposerPill[]): ChatTuning {
	const focus_entities = pills.filter((p) => p.kind === 'entity').map((p) => p.value);
	const categoryPill = pills.find((p) => p.kind === 'category');
	const stylePill = pills.find((p) => p.kind === 'style');
	const datePill = pills.find((p) => p.kind === 'date');
	const privatePill = pills.find((p) => p.kind === 'private');

	const tuning: ChatTuning = {};
	if (focus_entities.length > 0) tuning.focus_entities = focus_entities;
	if (categoryPill) tuning.focus_category = categoryPill.value;
	if (datePill) tuning.note_date = datePill.value;
	if (privatePill) tuning.visibility = 'private';
	if (stylePill) {
		tuning.style = stylePill.value;
		if (stylePill.value === 'deep_search') {
			tuning.deep_search = true;
		}
	}
	return tuning;
}
