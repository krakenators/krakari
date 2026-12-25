<script lang="ts">
	import {
		ArrowUp,
		Calendar,
		Camera,
		Check,
		ChevronLeft,
		ChevronRight,
		Compass,
		FileText,
		FolderOpen,
		Loader2,
		Lock,
		Mic,
		MicOff,
		NotebookPen,
		Paperclip,
		Plus,
		Search,
		SlidersHorizontal,
		Sparkles,
		Star,
		Upload,
		Users,
		X
	} from 'lucide-svelte';
	import { onDestroy, onMount } from 'svelte';
	import { buildTuningFromPills, getComposerActions } from '$lib/composer/registry';
	import type {
		ComposerActionDefinition,
		ComposerActionKind,
		ComposerDraftPayload,
		ComposerMode,
		ComposerPill
	} from '$lib/composer/types';
	import { appState } from '$lib/stores/user.svelte';

	interface SpeechRecognitionLike {
		continuous: boolean;
		interimResults: boolean;
		lang: string;
		onstart: (() => void) | null;
		onresult: ((e: SpeechRecognitionResultEventLike) => void) | null;
		onerror: ((e: { error?: string }) => void) | null;
		onend: (() => void) | null;
		start: () => void;
		stop: () => void;
	}

	interface SpeechRecognitionResultEventLike {
		resultIndex: number;
		results: {
			length: number;
			[idx: number]: {
				isFinal: boolean;
				[alt: number]: { transcript: string };
			};
		};
	}

	let {
		busy = false,
		initialMode = 'ask',
		initialText = '',
		allowModeSwitch = false,
		placeholderAsk = 'Ask anything, share an update, or attach a file…',
		placeholderNote = 'Jot down a note, caption a photo, or attach a PDF…',
		onSubmit
	}: {
		busy?: boolean;
		initialMode?: ComposerMode;
		initialText?: string;
		allowModeSwitch?: boolean;
		placeholderAsk?: string;
		placeholderNote?: string;
		onSubmit: (payload: ComposerDraftPayload) => Promise<void> | void;
	} = $props();

	interface AttachedItem {
		id: string;
		file: File;
		previewUrl: string | null;
	}
	const MAX_ATTACHMENTS = 10;

	let mode = $state<ComposerMode>('ask');
	let text = $state<string>('');
	let appliedInitialText = $state<string>('');
	let submitting = $state<boolean>(false);
	let attachedItems = $state<AttachedItem[]>([]);
	let pills = $state<ComposerPill[]>([]);
	let menuOpen = $state<boolean>(false);
	let activeSubmenu = $state<ComposerActionKind | null>(null);
	let submenuSearch = $state<string>('');
	let dateInput = $state<string>('');
	let dragActive = $state<boolean>(false);
	let fileInputEl = $state<HTMLInputElement | null>(null);
	let photoInputEl = $state<HTMLInputElement | null>(null);
	let textareaEl = $state<HTMLTextAreaElement | null>(null);

	// Voice dictation (Web Speech API - only enabled in secure contexts: HTTPS or localhost)
	let speechSupported = $state<boolean>(false);
	let listening = $state<boolean>(false);
	let interimTranscript = $state<string>('');
	let speechError = $state<string | null>(null);
	let recognition: SpeechRecognitionLike | null = null;

	$effect(() => {
		mode = initialMode;
	});

	$effect(() => {
		if (initialText && initialText !== appliedInitialText) {
			appliedInitialText = initialText;
			text = initialText;
		}
	});

	onMount(() => {
		if (typeof window !== 'undefined') {
			const w = window as unknown as {
				SpeechRecognition?: new () => SpeechRecognitionLike;
				webkitSpeechRecognition?: new () => SpeechRecognitionLike;
			};
			speechSupported = Boolean(
				window.isSecureContext && (w.SpeechRecognition || w.webkitSpeechRecognition)
			);
		}
	});

	onDestroy(() => {
		if (recognition) {
			try {
				recognition.stop();
			} catch {
				// ignore
			}
		}
		clearAttachment();
	});

	let actions = $derived(getComposerActions(mode, appState.entities));
	let steeringActions = $derived(
		actions.filter((a) => !['photo', 'file', 'private', 'verbatim'].includes(a.id))
	);
	let activeActionDef = $derived(
		activeSubmenu ? actions.find((a) => a.id === activeSubmenu) ?? null : null
	);
	let filteredSubmenuOptions = $derived.by(() => {
		const opts = activeActionDef?.options ?? [];
		const q = submenuSearch.trim().toLowerCase();
		if (!q) return opts;
		return opts.filter(
			(o) =>
				o.label.toLowerCase().includes(q) ||
				(o.hint || '').toLowerCase().includes(q) ||
				o.value.toLowerCase().includes(q)
		);
	});
	let saveVerbatim = $derived(pills.some((p) => p.kind === 'verbatim'));
	let isPrivate = $derived(pills.some((p) => p.kind === 'private'));
	let selectedDestination = $derived(pills.find((p) => p.kind === 'destination')?.value ?? undefined);
	let isDirectSave = $derived(
		mode === 'note' ||
			saveVerbatim ||
			Boolean(selectedDestination && selectedDestination !== 'household') ||
			attachedItems.length > 0
	);

	let canSubmit = $derived(
		!busy &&
			!submitting &&
			(text.trim().length > 0 || interimTranscript.trim().length > 0 || attachedItems.length > 0)
	);

	function clearAttachment() {
		for (const item of attachedItems) {
			if (item.previewUrl) URL.revokeObjectURL(item.previewUrl);
		}
		attachedItems = [];
	}

	function removeAttachment(id: string) {
		const target = attachedItems.find((i) => i.id === id);
		if (target?.previewUrl) URL.revokeObjectURL(target.previewUrl);
		attachedItems = attachedItems.filter((i) => i.id !== id);
	}

	function attachSelectedFiles(fileList: File[]) {
		if (!fileList.length) return;
		const next = [...attachedItems];
		for (const file of fileList) {
			if (next.length >= MAX_ATTACHMENTS) break;
			const duplicate = next.some(
				(item) => item.file.name === file.name && item.file.size === file.size && item.file.lastModified === file.lastModified
			);
			if (duplicate) continue;
			next.push({
				id: `${file.name}-${file.size}-${file.lastModified}-${Math.random().toString(36).slice(2, 7)}`,
				file,
				previewUrl: file.type.startsWith('image/') ? URL.createObjectURL(file) : null
			});
		}
		attachedItems = next;
	}

	function setMode(next: ComposerMode) {
		mode = next;
		if (next === 'note') {
			pills = pills.filter((p) => p.kind !== 'style');
		} else {
			pills = pills.filter((p) => p.kind !== 'date');
			clearAttachment();
		}
		activeSubmenu = null;
		submenuSearch = '';
	}

	function closeMenu() {
		menuOpen = false;
		activeSubmenu = null;
		submenuSearch = '';
	}

	function toggleMenu() {
		menuOpen = !menuOpen;
		if (!menuOpen) {
			activeSubmenu = null;
			submenuSearch = '';
		}
	}

	function togglePrivatePill() {
		const exists = pills.some((p) => p.kind === 'private');
		pills = exists
			? pills.filter((p) => p.kind !== 'private')
			: [...pills, { id: 'private:true', kind: 'private', label: 'Private', value: 'private' }];
	}

	function toggleVerbatimPill() {
		const exists = pills.some((p) => p.kind === 'verbatim');
		pills = exists
			? pills.filter((p) => p.kind !== 'verbatim')
			: [...pills, { id: 'verbatim:true', kind: 'verbatim', label: 'Save verbatim', value: 'true' }];
	}

	function handleActionClick(action: ComposerActionDefinition) {
		if (action.id === 'photo') {
			closeMenu();
			photoInputEl?.click();
			return;
		}
		if (action.id === 'file') {
			closeMenu();
			fileInputEl?.click();
			return;
		}
		if (action.id === 'verbatim') {
			toggleVerbatimPill();
			closeMenu();
			return;
		}
		if (action.id === 'private') {
			togglePrivatePill();
			closeMenu();
			return;
		}
		submenuSearch = '';
		activeSubmenu = action.id;
	}

	function handleFileSelected(e: Event) {
		const input = e.currentTarget as HTMLInputElement;
		const selected = input.files ? Array.from(input.files) : [];
		if (selected.length > 0) {
			attachSelectedFiles(selected);
		}
		input.value = '';
	}

	function handlePaste(e: ClipboardEvent) {
		const items = e.clipboardData?.items;
		if (!items) return;
		const pastedFiles: File[] = [];
		for (const item of items) {
			if (item.kind === 'file') {
				const file = item.getAsFile();
				if (file) pastedFiles.push(file);
			}
		}
		if (pastedFiles.length > 0) {
			e.preventDefault();
			attachSelectedFiles(pastedFiles);
		}
	}

	function handleDragOver(e: DragEvent) {
		if (e.dataTransfer?.types.includes('Files')) {
			e.preventDefault();
			dragActive = true;
		}
	}

	function handleDragLeave(e: DragEvent) {
		const target = e.currentTarget as HTMLElement;
		if (!target.contains(e.relatedTarget as Node | null)) {
			dragActive = false;
		}
	}

	function handleDrop(e: DragEvent) {
		e.preventDefault();
		dragActive = false;
		const dropped = e.dataTransfer?.files ? Array.from(e.dataTransfer.files) : [];
		if (dropped.length > 0) {
			attachSelectedFiles(dropped);
		}
	}

	function toggleDictation() {
		if (!speechSupported || typeof window === 'undefined') return;
		speechError = null;
		if (listening && recognition) {
			recognition.stop();
			listening = false;
			interimTranscript = '';
			return;
		}

		const w = window as unknown as {
			SpeechRecognition?: new () => SpeechRecognitionLike;
			webkitSpeechRecognition?: new () => SpeechRecognitionLike;
		};
		const Ctor = w.SpeechRecognition || w.webkitSpeechRecognition;
		if (!Ctor) return;

		const isMobile = /iPhone|iPad|iPod|Android/i.test(navigator.userAgent);
		const rec = new Ctor();
		rec.continuous = !isMobile;
		rec.interimResults = true;
		rec.lang = navigator.language || 'en-US';

		rec.onstart = () => {
			listening = true;
			speechError = null;
		};
		rec.onresult = (event) => {
			let finalChunk = '';
			let interimChunk = '';
			for (let i = event.resultIndex; i < event.results.length; i++) {
				const res = event.results[i];
				const piece = res[0]?.transcript || '';
				if (res.isFinal) {
					finalChunk += piece;
				} else {
					interimChunk += piece;
				}
			}
			if (finalChunk.trim()) {
				text = text.trim() ? `${text.trim()} ${finalChunk.trim()}` : finalChunk.trim();
				autoResize();
			}
			interimTranscript = interimChunk.trim();
		};
		rec.onerror = (ev) => {
			listening = false;
			interimTranscript = '';
			if (ev?.error && ev.error !== 'aborted' && ev.error !== 'no-speech') {
				speechError =
					ev.error === 'not-allowed' || ev.error === 'service-not-allowed'
						? 'Microphone permission blocked by browser.'
						: `Dictation error: ${ev.error}`;
			}
		};
		rec.onend = () => {
			listening = false;
			interimTranscript = '';
		};

		recognition = rec;
		try {
			rec.start();
		} catch {
			listening = false;
			speechError = 'Could not start voice dictation.';
		}
	}

	function toggleOptionPill(action: ComposerActionDefinition, label: string, value: string) {
		const pillId = `${action.id}:${value}`;
		const exists = pills.some((p) => p.id === pillId);
		if (exists) {
			pills = pills.filter((p) => p.id !== pillId);
		} else if (action.multi) {
			pills = [...pills, { id: pillId, kind: action.id, label, value }];
		} else {
			pills = [
				...pills.filter((p) => p.kind !== action.id),
				{ id: pillId, kind: action.id, label, value }
			];
			closeMenu();
		}
	}

	function applyDatePill() {
		if (!dateInput) return;
		pills = [
			...pills.filter((p) => p.kind !== 'date'),
			{ id: `date:${dateInput}`, kind: 'date', label: `Date: ${dateInput}`, value: dateInput }
		];
		closeMenu();
	}

	function removePill(id: string) {
		pills = pills.filter((p) => p.id !== id);
	}

	function autoResize() {
		if (!textareaEl) return;
		textareaEl.style.height = 'auto';
		textareaEl.style.height = `${Math.min(textareaEl.scrollHeight, 160)}px`;
	}

	async function submitDraft() {
		if (!canSubmit) return;
		let combinedText = text.trim();
		if (listening && recognition) {
			if (interimTranscript.trim()) {
				combinedText = combinedText
					? `${combinedText} ${interimTranscript.trim()}`
					: interimTranscript.trim();
			}
			recognition.stop();
			listening = false;
			interimTranscript = '';
		}
		const files = attachedItems.map((i) => i.file);
		const payload: ComposerDraftPayload = {
			mode,
			saveVerbatim,
			visibility: isPrivate ? 'private' : 'household',
			text: combinedText,
			file: files[0] ?? null,
			files,
			pills: [...pills],
			tuning: buildTuningFromPills(pills),
			noteDate: pills.find((p) => p.kind === 'date')?.value ?? null,
			category: pills.find((p) => p.kind === 'category')?.value ?? null,
			entities: pills.filter((p) => p.kind === 'entity').map((p) => p.value),
			domain: selectedDestination
		};

		submitting = true;
		closeMenu();
		try {
			await onSubmit(payload);
			text = '';
			clearAttachment();
			pills = pills.filter(
				(p) =>
					p.kind !== 'date' &&
					p.kind !== 'verbatim' &&
					p.kind !== 'private' &&
					p.kind !== 'destination'
			);
			if (textareaEl) textareaEl.style.height = 'auto';
		} finally {
			submitting = false;
		}
	}

	function handleKeydown(e: KeyboardEvent) {
		if (e.key === 'Enter' && !e.shiftKey) {
			e.preventDefault();
			submitDraft();
		}
	}

	function iconForAction(kind: ComposerActionKind) {
		switch (kind) {
			case 'photo':
				return Camera;
			case 'file':
				return Paperclip;
			case 'verbatim':
				return NotebookPen;
			case 'private':
				return Lock;
			case 'entity':
				return Users;
			case 'category':
				return FolderOpen;
			case 'style':
				return SlidersHorizontal;
			case 'date':
				return Calendar;
			case 'destination':
				return Compass;
			default:
				return Sparkles;
		}
	}
</script>

<div class="relative mx-auto w-full max-w-3xl">
	<!-- Hidden pickers: Photo (camera/library) & General File -->
	<input
		bind:this={photoInputEl}
		type="file"
		accept="image/*"
		multiple
		class="hidden"
		onchange={handleFileSelected}
	/>
	<input
		bind:this={fileInputEl}
		type="file"
		accept=".pdf,.txt,.eml,.md,.csv,.json,image/*,application/pdf,text/plain,message/rfc822"
		multiple
		class="hidden"
		onchange={handleFileSelected}
	/>

	<!-- Spacious '+' Bottom Sheet (mobile) / Popover (desktop) -->
	{#if menuOpen}
		<button
			type="button"
			aria-label="Close composer menu"
			onclick={closeMenu}
			class="fixed inset-0 z-30 cursor-default bg-stone-950/30 backdrop-blur-[1px] sm:bg-transparent sm:backdrop-blur-none"
		></button>

		<div
			class="fixed inset-x-0 bottom-0 z-40 max-h-[80vh] overflow-hidden rounded-t-3xl border border-stone-200/90 bg-white shadow-2xl sm:absolute sm:inset-x-auto sm:bottom-full sm:left-0 sm:mb-2 sm:w-[26rem] sm:rounded-2xl dark:border-stone-700/80 dark:bg-[#222220]"
		>
			<!-- Mobile drag handle -->
			<div class="flex justify-center pt-2.5 pb-1 sm:hidden">
				<span class="h-1 w-10 rounded-full bg-stone-300 dark:bg-stone-600"></span>
			</div>

			{#if !activeActionDef}
				<div class="flex items-center justify-between border-b border-stone-100 px-4 py-2.5 dark:border-stone-800">
					<p class="text-xs font-semibold tracking-wider text-stone-500 uppercase dark:text-stone-400">
						Options & Steering
					</p>
					<button
						type="button"
						onclick={closeMenu}
						aria-label="Close"
						class="rounded-lg p-1 text-stone-400 hover:bg-stone-100 hover:text-stone-700 dark:hover:bg-stone-800 dark:hover:text-stone-200"
					>
						<X class="h-4 w-4" />
					</button>
				</div>

				<div class="max-h-[68vh] space-y-3 overflow-y-auto p-3 sm:max-h-[28rem]">
					<!-- Big 2-column Quick Toggle Tiles -->
					<div class="grid grid-cols-2 gap-2">
						<button
							type="button"
							onclick={() => {
								togglePrivatePill();
								closeMenu();
							}}
							class="flex flex-col items-start gap-1.5 rounded-2xl border p-3 text-left transition active:scale-[0.98] {isPrivate
								? 'border-amber-400 bg-amber-50/90 text-amber-950 dark:border-amber-500/60 dark:bg-amber-500/15 dark:text-amber-200'
								: 'border-stone-200/90 bg-stone-50/70 text-stone-800 hover:bg-stone-100 dark:border-stone-700/80 dark:bg-stone-900/60 dark:text-stone-200 dark:hover:bg-stone-800'}"
						>
							<div class="flex w-full items-center justify-between">
								<span
									class="flex h-8 w-8 items-center justify-center rounded-xl {isPrivate
										? 'bg-amber-200/80 text-amber-900 dark:bg-amber-500/30 dark:text-amber-200'
										: 'bg-white text-stone-700 shadow-2xs dark:bg-stone-800 dark:text-stone-300'}"
								>
									<Lock class="h-4 w-4" />
								</span>
								{#if isPrivate}
									<Check class="h-4 w-4 text-amber-700 dark:text-amber-400" />
								{/if}
							</div>
							<div>
								<div class="text-sm font-semibold">Private</div>
								<div class="text-[11px] leading-snug text-stone-500 dark:text-stone-400">
									Only visible to you
								</div>
							</div>
						</button>

						{#if mode === 'ask'}
							<button
								type="button"
								onclick={() => {
									toggleVerbatimPill();
									closeMenu();
								}}
								class="flex flex-col items-start gap-1.5 rounded-2xl border p-3 text-left transition active:scale-[0.98] {saveVerbatim
									? 'border-emerald-400 bg-emerald-50/90 text-emerald-950 dark:border-emerald-500/60 dark:bg-emerald-500/15 dark:text-emerald-200'
									: 'border-stone-200/90 bg-stone-50/70 text-stone-800 hover:bg-stone-100 dark:border-stone-700/80 dark:bg-stone-900/60 dark:text-stone-200 dark:hover:bg-stone-800'}"
							>
								<div class="flex w-full items-center justify-between">
									<span
										class="flex h-8 w-8 items-center justify-center rounded-xl {saveVerbatim
											? 'bg-emerald-200/80 text-emerald-900 dark:bg-emerald-500/30 dark:text-emerald-200'
											: 'bg-white text-stone-700 shadow-2xs dark:bg-stone-800 dark:text-stone-300'}"
									>
										<NotebookPen class="h-4 w-4" />
									</span>
									{#if saveVerbatim}
										<Check class="h-4 w-4 text-emerald-700 dark:text-emerald-400" />
									{/if}
								</div>
								<div>
									<div class="text-sm font-semibold">Save Verbatim</div>
									<div class="text-[11px] leading-snug text-stone-500 dark:text-stone-400">
										Skip Q&amp;A, save directly
									</div>
								</div>
							</button>
						{:else}
							<button
								type="button"
								onclick={() => {
									closeMenu();
									photoInputEl?.click();
								}}
								class="flex flex-col items-start gap-1.5 rounded-2xl border border-stone-200/90 bg-stone-50/70 p-3 text-left text-stone-800 transition hover:bg-stone-100 active:scale-[0.98] dark:border-stone-700/80 dark:bg-stone-900/60 dark:text-stone-200 dark:hover:bg-stone-800"
							>
								<span
									class="flex h-8 w-8 items-center justify-center rounded-xl bg-white text-stone-700 shadow-2xs dark:bg-stone-800 dark:text-stone-300"
								>
									<Camera class="h-4 w-4" />
								</span>
								<div>
									<div class="text-sm font-semibold">Photo / Scan</div>
									<div class="text-[11px] leading-snug text-stone-500 dark:text-stone-400">
										Receipt or label OCR
									</div>
								</div>
							</button>
						{/if}
					</div>

					<!-- Steering & Context Actions -->
					<div class="space-y-1">
						{#each steeringActions as action (action.id)}
							{@const Icon = iconForAction(action.id)}
							{@const selectedCount = pills.filter((p) => p.kind === action.id).length}
							<button
								type="button"
								onclick={() => handleActionClick(action)}
								class="flex w-full items-center gap-3 rounded-2xl px-3 py-2.5 text-left transition hover:bg-stone-100 active:scale-[0.99] dark:hover:bg-stone-800"
							>
								<span
									class="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-stone-100 text-stone-700 dark:bg-stone-800 dark:text-stone-300"
								>
									<Icon class="h-4 w-4" />
								</span>
								<div class="min-w-0 flex-1">
									<div class="flex items-center gap-1.5">
										<span class="text-sm font-medium text-stone-900 dark:text-stone-100">
											{action.label}
										</span>
										{#if selectedCount > 0}
											<span
												class="rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-semibold text-amber-900 dark:bg-amber-500/20 dark:text-amber-300"
											>
												{selectedCount}
											</span>
										{/if}
									</div>
									<p class="truncate text-xs text-stone-500 dark:text-stone-400">
										{action.description}
									</p>
								</div>
								<ChevronRight class="h-4 w-4 shrink-0 text-stone-400" />
							</button>
						{/each}
					</div>
				</div>
			{:else}
				<div class="flex items-center justify-between gap-2 border-b border-stone-100 px-3 py-2.5 dark:border-stone-800">
					<div class="flex items-center gap-1.5">
						<button
							type="button"
							onclick={() => {
								activeSubmenu = null;
								submenuSearch = '';
							}}
							class="rounded-lg p-1.5 text-stone-500 hover:bg-stone-100 dark:text-stone-400 dark:hover:bg-stone-800"
						>
							<ChevronLeft class="h-4 w-4" />
						</button>
						<span class="text-sm font-semibold text-stone-800 dark:text-stone-100">
							{activeActionDef.label}
						</span>
					</div>
					<button
						type="button"
						onclick={closeMenu}
						class="rounded-lg px-2 py-1 text-xs font-medium text-amber-800 hover:bg-amber-50 dark:text-amber-400 dark:hover:bg-stone-800"
					>
						Done
					</button>
				</div>

				{#if activeActionDef.id === 'date'}
					<div class="space-y-3 p-4">
						<label class="block text-xs font-medium text-stone-600 dark:text-stone-300">
							Document / note date
							<input
								type="date"
								bind:value={dateInput}
								class="mt-1.5 w-full rounded-xl border border-stone-300 bg-stone-50 px-3 py-2.5 text-sm text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
							/>
						</label>
						<button
							type="button"
							disabled={!dateInput}
							onclick={applyDatePill}
							class="w-full rounded-xl bg-amber-700 py-2.5 text-xs font-semibold text-white transition hover:bg-amber-800 disabled:opacity-40 dark:bg-amber-600 dark:text-stone-950"
						>
							Apply Date
						</button>
					</div>
				{:else if activeActionDef.options && activeActionDef.options.length > 0}
					{#if activeActionDef.options.length > 8}
						<div class="border-b border-stone-100 px-3 py-2 dark:border-stone-800">
							<div class="relative">
								<Search class="pointer-events-none absolute top-1/2 left-3 h-3.5 w-3.5 -translate-y-1/2 text-stone-400" />
								<input
									type="text"
									bind:value={submenuSearch}
									placeholder={`Filter ${activeActionDef.label.toLowerCase()}…`}
									class="w-full rounded-xl border border-stone-200 bg-stone-50 py-2 pr-3 pl-8 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
								/>
							</div>
						</div>
					{/if}
					<div class="max-h-72 space-y-1 overflow-y-auto p-2">
						{#if filteredSubmenuOptions.length === 0}
							<p class="p-4 text-center text-xs text-stone-500 dark:text-stone-400">
								No matches for "{submenuSearch}".
							</p>
						{:else}
							{#each filteredSubmenuOptions as opt (opt.value)}
								{@const selected = pills.some((p) => p.id === `${activeActionDef.id}:${opt.value}`)}
								<button
									type="button"
									onclick={() => toggleOptionPill(activeActionDef, opt.label, opt.value)}
									class="flex w-full items-center justify-between gap-2 rounded-xl px-3 py-2.5 text-left transition {selected
										? 'bg-amber-50 text-amber-950 dark:bg-amber-500/15 dark:text-amber-200'
										: 'text-stone-700 hover:bg-stone-100 dark:text-stone-200 dark:hover:bg-stone-800'}"
								>
									<div class="min-w-0">
										<div class="flex items-center gap-1.5">
											{#if opt.isCore}
												<Star class="h-3 w-3 shrink-0 fill-amber-500 text-amber-500" />
											{/if}
											<span class="truncate text-sm font-medium">{opt.label}</span>
										</div>
										{#if opt.hint}
											<div class="truncate text-[11px] capitalize text-stone-500 dark:text-stone-400">
												{opt.hint}
											</div>
										{/if}
									</div>
									{#if selected}
										<Check class="h-4 w-4 shrink-0 text-amber-700 dark:text-amber-400" />
									{/if}
								</button>
							{/each}
						{/if}
					</div>
				{:else}
					<p class="p-4 text-xs text-stone-500 dark:text-stone-400">
						No options available yet. Add household entries in Directory.
					</p>
				{/if}
			{/if}
		</div>
	{/if}

	<!-- Main Composer Surface (supports drag-and-drop & paste) -->
	<!-- svelte-ignore a11y_no_static_element_interactions -->
	<div
		ondragover={handleDragOver}
		ondragleave={handleDragLeave}
		ondrop={handleDrop}
		class="relative rounded-3xl border bg-white p-2.5 shadow-lg shadow-stone-900/5 transition focus-within:border-amber-500/60 focus-within:ring-2 focus-within:ring-amber-500/15 dark:bg-[#1e1e1c] dark:shadow-black/30 {dragActive
			? 'border-emerald-500 ring-2 ring-emerald-500/25 dark:border-emerald-400'
			: 'border-stone-200/90 dark:border-stone-700/80'}"
	>
		{#if dragActive}
			<div
				class="pointer-events-none absolute inset-0 z-10 flex items-center justify-center gap-2 rounded-3xl bg-emerald-50/95 text-sm font-semibold text-emerald-900 dark:bg-emerald-950/95 dark:text-emerald-200"
			>
				<Upload class="h-4 w-4" />
				<span>Drop photos, PDFs, or files to attach</span>
			</div>
		{/if}

		<!-- Active Steering Pills & Attached Files / Photo Thumbnails -->
		{#if attachedItems.length > 0 || pills.length > 0}
			<div class="mb-2 flex flex-wrap items-center gap-2 px-1.5 pt-0.5">
				{#each attachedItems as item (item.id)}
					<div
						class="inline-flex items-center gap-2 rounded-2xl bg-emerald-100/90 px-2.5 py-1.5 text-xs font-medium text-emerald-950 dark:bg-emerald-500/20 dark:text-emerald-200"
					>
						{#if item.previewUrl}
							<img
								src={item.previewUrl}
								alt="Preview"
								class="h-8 w-8 rounded-lg object-cover ring-1 ring-emerald-300/60"
							/>
						{:else}
							<FileText class="h-4 w-4 shrink-0" />
						{/if}
						<span class="max-w-44 truncate">{item.file.name}</span>
						<button
							type="button"
							aria-label={`Remove ${item.file.name}`}
							onclick={() => removeAttachment(item.id)}
							class="rounded-full p-0.5 hover:bg-emerald-200/80 dark:hover:bg-emerald-500/30"
						>
							<X class="h-3.5 w-3.5" />
						</button>
					</div>
				{/each}
				{#if attachedItems.length > 1}
					<span class="text-[11px] font-medium text-emerald-700 dark:text-emerald-300">
						{attachedItems.length} files (shared note)
					</span>
				{/if}
				{#each pills as pill (pill.id)}
					<span
						class="inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-medium {pill.kind === 'private'
							? 'bg-stone-200/90 text-stone-800 dark:bg-stone-700 dark:text-stone-100'
							: pill.kind === 'verbatim'
								? 'bg-emerald-100/90 text-emerald-950 dark:bg-emerald-500/20 dark:text-emerald-200'
								: 'bg-amber-100/80 text-amber-950 dark:bg-amber-500/20 dark:text-amber-200'}"
					>
						{#if pill.kind === 'private'}
							<Lock class="h-3 w-3" />
						{/if}
						<span>{pill.label}</span>
						<button
							type="button"
							aria-label={`Remove ${pill.label}`}
							onclick={() => removePill(pill.id)}
							class="rounded-full p-0.5 hover:bg-black/10 dark:hover:bg-white/10"
						>
							<X class="h-3 w-3" />
						</button>
					</span>
				{/each}
			</div>
		{/if}

		<!-- Live Voice Dictation Interim Banner -->
		{#if listening}
			<div
				class="mx-2 mb-1 flex items-center gap-2 rounded-xl bg-red-50 px-2.5 py-1 text-xs text-red-700 dark:bg-red-950/50 dark:text-red-300"
			>
				<span class="h-2 w-2 animate-pulse rounded-full bg-red-500"></span>
				<span class="truncate">
					{interimTranscript ? `Hearing: "${interimTranscript}"` : 'Listening… tap mic again to stop'}
				</span>
			</div>
		{:else if speechError}
			<div
				class="mx-2 mb-1 flex items-center justify-between gap-2 rounded-xl bg-amber-50 px-2.5 py-1 text-xs text-amber-800 dark:bg-amber-950/50 dark:text-amber-300"
			>
				<span class="truncate">{speechError}</span>
				<button type="button" onclick={() => (speechError = null)} class="text-[11px] underline">
					Dismiss
				</button>
			</div>
		{/if}

		<!-- Textarea -->
		<textarea
			bind:this={textareaEl}
			bind:value={text}
			rows={1}
			disabled={busy}
			oninput={autoResize}
			onkeydown={handleKeydown}
			onpaste={handlePaste}
			placeholder={mode === 'ask' ? placeholderAsk : placeholderNote}
			class="max-h-40 w-full resize-none bg-transparent px-2.5 py-1.5 text-[15px] leading-relaxed text-stone-900 placeholder:text-stone-400 focus:outline-none dark:text-stone-100 dark:placeholder:text-stone-500 {text
				? 'overflow-y-auto'
				: 'overflow-hidden'}"
		></textarea>

		<!-- Bottom Controls Row: '+' Options | Direct Attach File & Photo | Optional Mode | Mic | Send -->
		<div class="mt-1.5 flex items-center justify-between gap-2 px-1">
			<div class="flex items-center gap-1.5">
				<button
					type="button"
					onclick={toggleMenu}
					aria-label="Open composer options"
					aria-expanded={menuOpen}
					title="More options (Private, Save Verbatim, Date, Focus Entity)"
					class="flex h-9 w-9 items-center justify-center rounded-full border border-stone-200 bg-stone-50 text-stone-700 transition hover:bg-stone-200/70 active:scale-95 dark:border-stone-700 dark:bg-stone-800 dark:text-stone-200 dark:hover:bg-stone-700"
				>
					<Plus class="h-4 w-4 transition {menuOpen ? 'rotate-45' : ''}" />
				</button>

				<button
					type="button"
					disabled={busy}
					onclick={() => fileInputEl?.click()}
					aria-label="Attach PDF or file"
					title="Attach PDF, email, or document"
					class="flex h-9 w-9 items-center justify-center rounded-full border border-stone-200 bg-stone-50 text-stone-600 transition hover:bg-stone-200/70 hover:text-stone-900 active:scale-95 disabled:opacity-40 dark:border-stone-700 dark:bg-stone-800 dark:text-stone-300 dark:hover:bg-stone-700"
				>
					<Paperclip class="h-4 w-4" />
				</button>

				<button
					type="button"
					disabled={busy}
					onclick={() => photoInputEl?.click()}
					aria-label="Attach photo or scan"
					title="Attach photo or scan (Vision OCR)"
					class="flex h-9 w-9 items-center justify-center rounded-full border border-stone-200 bg-stone-50 text-stone-600 transition hover:bg-stone-200/70 hover:text-stone-900 active:scale-95 disabled:opacity-40 dark:border-stone-700 dark:bg-stone-800 dark:text-stone-300 dark:hover:bg-stone-700"
				>
					<Camera class="h-4 w-4" />
				</button>

				{#if allowModeSwitch}
					<div
						role="tablist"
						aria-label="Composer mode"
						class="inline-flex items-center rounded-full bg-stone-100 p-0.5 dark:bg-stone-800/90"
					>
						<button
							type="button"
							role="tab"
							aria-selected={mode === 'ask'}
							onclick={() => setMode('ask')}
							class="inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-medium transition {mode === 'ask'
								? 'bg-white text-stone-950 shadow-2xs dark:bg-stone-700 dark:text-stone-50'
								: 'text-stone-500 hover:text-stone-800 dark:text-stone-400 dark:hover:text-stone-200'}"
						>
							<Sparkles class="h-3 w-3" />
							<span>Ask</span>
						</button>
						<button
							type="button"
							role="tab"
							aria-selected={mode === 'note'}
							onclick={() => setMode('note')}
							class="inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-xs font-medium transition {mode === 'note'
								? 'bg-white text-stone-950 shadow-2xs dark:bg-stone-700 dark:text-stone-50'
								: 'text-stone-500 hover:text-stone-800 dark:text-stone-400 dark:hover:text-stone-200'}"
						>
							<NotebookPen class="h-3 w-3" />
							<span>Save Note</span>
						</button>
					</div>
				{/if}
			</div>

			<div class="flex items-center gap-1.5">
				{#if speechSupported}
					<button
						type="button"
						disabled={busy}
						onclick={toggleDictation}
						aria-label={listening ? 'Stop voice dictation' : 'Start voice dictation'}
						title={listening ? 'Stop dictation' : 'Dictate with microphone'}
						class="flex h-9 w-9 items-center justify-center rounded-full border transition active:scale-95 disabled:opacity-40 {listening
							? 'border-red-400 bg-red-500 text-white shadow-xs'
							: 'border-stone-200 bg-stone-50 text-stone-600 hover:bg-stone-200/70 dark:border-stone-700 dark:bg-stone-800 dark:text-stone-300 dark:hover:bg-stone-700'}"
					>
						{#if listening}
							<MicOff class="h-4 w-4" />
						{:else}
							<Mic class="h-4 w-4" />
						{/if}
					</button>
				{/if}

				<button
					type="button"
					disabled={!canSubmit}
					onclick={submitDraft}
					aria-label={isDirectSave ? 'Save to Krakari' : 'Send message'}
					class="inline-flex h-9 items-center gap-1.5 rounded-full px-3.5 text-xs font-semibold transition active:scale-95 disabled:opacity-35 {isDirectSave
						? 'bg-emerald-700 text-white hover:bg-emerald-800 dark:bg-emerald-500 dark:text-stone-950 dark:hover:bg-emerald-400'
						: 'bg-stone-900 text-stone-50 hover:bg-stone-800 dark:bg-amber-600 dark:text-stone-950 dark:hover:bg-amber-500'}"
				>
					{#if busy}
						<Loader2 class="h-4 w-4 animate-spin" />
						<span>{isDirectSave ? 'Saving' : 'Thinking'}</span>
					{:else if isDirectSave}
						<span>Save</span>
						<ArrowUp class="h-3.5 w-3.5" />
					{:else}
						<ArrowUp class="h-4 w-4" />
					{/if}
				</button>
			</div>
		</div>
	</div>
</div>
