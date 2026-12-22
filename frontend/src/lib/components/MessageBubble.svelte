<script lang="ts">
	import {
		ChevronDown,
		ChevronUp,
		FileText,
		Paperclip,
		Search,
		Sparkles,
		UtensilsCrossed
	} from 'lucide-svelte';
	import type { ChatMessage, IngestResponse, MCPPendingAction, MealPlanData, TaskItem } from '$lib/api/types';
	import ActionConfirmCard from '$lib/components/ActionConfirmCard.svelte';
	import BottomSheet from '$lib/components/BottomSheet.svelte';
	import CaptureResultCard from '$lib/components/CaptureResultCard.svelte';
	import ListsPanel from '$lib/components/ListsPanel.svelte';
	import MealPlanCard from '$lib/components/MealPlanCard.svelte';
	import TaskCardInline from '$lib/components/TaskCardInline.svelte';
	import { appState } from '$lib/stores/user.svelte';
	import { formatShortDate, renderMarkdown } from '$lib/utils/markdown';

	let {
		message,
		isLatest = false,
		busy = false,
		onQuickReply
	}: {
		message: ChatMessage;
		isLatest?: boolean;
		busy?: boolean;
		onQuickReply?: (reply: string) => void;
	} = $props();

	let showTrace = $state(false);
	let groceriesSheetOpen = $state(false);

	let renderedHtml = $derived(message.role === 'assistant' ? renderMarkdown(message.content) : '');
	let mealPlans = $derived(
		Array.isArray(message.metadata?.meal_plans)
			? (message.metadata.meal_plans as MealPlanData[])
			: []
	);
	let captures = $derived(
		Array.isArray(message.metadata?.captures)
			? (message.metadata.captures as IngestResponse[])
			: []
	);
	let inlineTasks = $derived(
		Array.isArray(message.metadata?.tasks) ? (message.metadata.tasks as TaskItem[]) : []
	);
	let pendingActions = $derived(
		Array.isArray(message.metadata?.pending_actions)
			? (message.metadata.pending_actions as MCPPendingAction[])
			: []
	);
	let quickReplies = $derived(
		Array.isArray(message.metadata?.quick_replies)
			? (message.metadata.quick_replies as unknown[])
					.map((opt) => String(opt).trim())
					.filter(Boolean)
			: []
	);
	let attachmentMeta = $derived(
		(message.metadata?.attachment ?? null) as { filename?: string } | null
	);
	let tuningSummary = $derived.by(() => {
		const tuning = (message.metadata?.tuning ?? null) as Record<string, unknown> | null;
		if (!tuning) return [];
		const chips: string[] = [];
		if (Array.isArray(tuning.focus_entities)) {
			for (const ent of tuning.focus_entities) chips.push(String(ent));
		}
		if (typeof tuning.focus_category === 'string' && tuning.focus_category) {
			chips.push(tuning.focus_category);
		}
		if (typeof tuning.style === 'string' && tuning.style) {
			chips.push(tuning.style.replace(/_/g, ' '));
		}
		if (typeof tuning.note_date === 'string' && tuning.note_date) {
			chips.push(`Date: ${tuning.note_date}`);
		}
		return chips;
	});
</script>

{#if message.role === 'user'}
	<div class="flex justify-end">
		<div class="max-w-[85%] space-y-1.5 sm:max-w-[75%]">
			{#if tuningSummary.length > 0}
				<div class="flex flex-wrap justify-end gap-1">
					{#each tuningSummary as chip (chip)}
						<span
							class="rounded-full bg-amber-100/80 px-2 py-0.5 text-[10px] font-medium capitalize text-amber-900 dark:bg-amber-500/20 dark:text-amber-300"
						>
							{chip}
						</span>
					{/each}
				</div>
			{/if}
			{#if attachmentMeta?.filename}
				<div class="flex justify-end">
					<span
						class="inline-flex items-center gap-1.5 rounded-full bg-emerald-100/90 px-2.5 py-0.5 text-[11px] font-medium text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300"
					>
						<Paperclip class="h-3 w-3" />
						<span class="max-w-52 truncate">{attachmentMeta.filename}</span>
					</span>
				</div>
			{/if}
			<div
				class="rounded-2xl rounded-tr-sm bg-stone-900 px-4 py-2.5 text-[15px] leading-relaxed whitespace-pre-wrap text-stone-50 shadow-xs dark:bg-stone-800 dark:text-stone-100"
			>
				{message.content}
			</div>
		</div>
	</div>
{:else if message.role === 'assistant'}
	<div class="flex items-start gap-3">
		<div
			class="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-300"
		>
			<Sparkles class="h-3.5 w-3.5" />
		</div>
		<div class="min-w-0 flex-1 space-y-3">
			<!-- Markdown Reply -->
			{#if message.content}
				<div class="prose-brain text-stone-800 dark:text-stone-200">
					<!-- eslint-disable-next-line svelte/no-at-html-tags -->
					{@html renderedHtml}
				</div>
			{/if}

			<!-- Persisted Captured / Refined Record Cards -->
			{#if captures.length > 0}
				<div class="space-y-2.5">
					{#each captures as cap, idx (`${cap.document_id}-${idx}`)}
						<CaptureResultCard result={cap} />
					{/each}
				</div>
			{/if}

			<!-- Persisted Inline Actionable Task Cards -->
			{#if inlineTasks.length > 0}
				<div class="space-y-2">
					{#each inlineTasks as task, idx (`${task.id}-${idx}`)}
						<TaskCardInline {task} />
					{/each}
				</div>
			{/if}

			<!-- Persisted Rich Meal Plan Cards (Web Links + 1-Tap Save + Live Deal Links) -->
			{#if mealPlans.length > 0}
				<div class="space-y-2.5">
					{#each mealPlans as plan, idx (`meal-plan-${idx}`)}
						<MealPlanCard {plan} onOpenGroceries={() => (groceriesSheetOpen = true)} />
					{/each}
				</div>
			{/if}

			<!-- Persisted MCP External Action Confirmation Cards -->
			{#if pendingActions.length > 0}
				<div class="space-y-2">
					{#each pendingActions as action, idx (`${action.id}-${idx}`)}
						<ActionConfirmCard {action} />
					{/each}
				</div>
			{/if}

			<!-- 1-Tap Clarification Quick-Reply Chips -->
			{#if isLatest && !busy && quickReplies.length > 0 && onQuickReply}
				<div class="flex flex-wrap gap-2 pt-0.5">
					{#each quickReplies as reply (reply)}
						{@const isAsIs = reply.toLowerCase().includes('as-is') || reply.toLowerCase().includes('as is')}
						<button
							type="button"
							onclick={() => onQuickReply(reply)}
							class="rounded-full border px-3 py-1.5 text-xs font-medium transition active:scale-95 {isAsIs
								? 'border-stone-300 bg-white text-stone-600 hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-300 dark:hover:bg-stone-800'
								: 'border-amber-300/90 bg-amber-50/90 text-amber-950 hover:border-amber-400 hover:bg-amber-100/90 dark:border-amber-500/40 dark:bg-amber-500/15 dark:text-amber-200 dark:hover:bg-amber-500/25'}"
						>
							{reply}
						</button>
					{/each}
				</div>
			{/if}

			<!-- Clickable Source Cards -->
			{#if message.sources && message.sources.length > 0}
				<div class="flex flex-wrap gap-2">
					{#each message.sources as src (src.document_id)}
						<button
							type="button"
							onclick={() => appState.openSourceDrawer(src.document_id)}
							class="group inline-flex max-w-full items-center gap-2 rounded-xl border border-stone-200/90 bg-white px-3 py-1.5 text-left text-xs shadow-2xs transition hover:border-amber-400/80 hover:bg-amber-50/50 dark:border-stone-800 dark:bg-[#1e1e1c] dark:hover:border-amber-500/50 dark:hover:bg-stone-800"
						>
							{#if src.domain === 'kitchen'}
								<UtensilsCrossed class="h-3.5 w-3.5 shrink-0 text-amber-700 dark:text-amber-400" />
							{:else if src.s3_key || src.file_url}
								<Paperclip class="h-3.5 w-3.5 shrink-0 text-amber-700 dark:text-amber-400" />
							{:else}
								<FileText class="h-3.5 w-3.5 shrink-0 text-stone-400 group-hover:text-amber-700" />
							{/if}
							<span class="max-w-48 truncate font-medium text-stone-800 dark:text-stone-200">
								{src.title || 'Untitled record'}
							</span>
							{#if src.event_date || src.doc_date}
								<span class="shrink-0 text-[11px] text-stone-400">
									{formatShortDate(src.event_date || src.doc_date)}
								</span>
							{/if}
						</button>
					{/each}
				</div>
			{/if}

			<!-- Collapsible Search Trace -->
			{#if message.tool_calls && message.tool_calls.length > 0}
				<div>
					<button
						type="button"
						onclick={() => (showTrace = !showTrace)}
						class="inline-flex items-center gap-1.5 rounded-lg px-2 py-1 text-[11px] font-medium text-stone-500 transition hover:bg-stone-200/60 hover:text-stone-700 dark:text-stone-400 dark:hover:bg-stone-800 dark:hover:text-stone-200"
					>
						<Search class="h-3 w-3" />
						<span>Search trace ({message.tool_calls.length} {message.tool_calls.length === 1 ? 'step' : 'steps'})</span>
						{#if showTrace}
							<ChevronUp class="h-3 w-3" />
						{:else}
							<ChevronDown class="h-3 w-3" />
						{/if}
					</button>
					{#if showTrace}
						<div
							class="mt-1.5 space-y-1 rounded-xl border border-stone-200/80 bg-stone-100/70 p-2.5 font-mono text-[11px] text-stone-600 dark:border-stone-800 dark:bg-stone-900/70 dark:text-stone-400"
						>
							{#each message.tool_calls as call, i (`${i}-${call}`)}
								<div class="break-all">{i + 1}. {call}</div>
							{/each}
						</div>
					{/if}
				</div>
			{/if}
		</div>
	</div>
{/if}

<BottomSheet
	open={groceriesSheetOpen}
	title="Groceries & Lists"
	subtitle="Check off items or add new ones without leaving chat"
	onClose={() => (groceriesSheetOpen = false)}
>
	<ListsPanel initialListSlug="groceries" />
</BottomSheet>
