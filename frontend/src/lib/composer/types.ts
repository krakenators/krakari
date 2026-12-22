import type { ChatTuning, VisibilityScope } from '$lib/api/types';

export type ComposerMode = 'ask' | 'note';

export type ComposerActionKind =
	| 'photo'
	| 'file'
	| 'destination'
	| 'verbatim'
	| 'private'
	| 'entity'
	| 'category'
	| 'style'
	| 'date';

export interface ComposerPill {
	id: string;
	kind: ComposerActionKind;
	label: string;
	value: string;
}

export interface ComposerActionOption {
	label: string;
	value: string;
	hint?: string;
	isCore?: boolean;
}

export interface ComposerActionDefinition {
	id: ComposerActionKind;
	label: string;
	description: string;
	modes: ComposerMode[];
	multi?: boolean;
	badge?: string;
	options?: ComposerActionOption[];
}

export interface ComposerDraftPayload {
	mode: ComposerMode;
	saveVerbatim: boolean;
	visibility: VisibilityScope;
	text: string;
	file: File | null;
	files: File[];
	pills: ComposerPill[];
	tuning: ChatTuning;
	noteDate: string | null;
	category: string | null;
	entities: string[];
	domain?: string;
}
