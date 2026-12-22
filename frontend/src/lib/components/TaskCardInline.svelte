<script lang="ts">
	import { Calendar, CheckCircle2, Circle, Clock, Repeat, Users } from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type { TaskItem } from '$lib/api/types';
	import { formatShortDate } from '$lib/utils/markdown';

	let { task: initialTask }: { task: TaskItem } = $props();

	let overrideTask = $state<TaskItem | null>(null);
	let task = $derived(overrideTask ?? initialTask);
	let saving = $state(false);

	$effect(() => {
		void initialTask.id;
		void initialTask.status;
		void initialTask.updated_at;
		overrideTask = null;
	});

	async function toggleDone() {
		if (saving || task.deleted) return;
		saving = true;
		const nextStatus = task.status === 'done' ? 'open' : 'done';
		try {
			overrideTask = await api.updateTask(task.id, { status: nextStatus });
		} catch (err) {
			console.error('Failed to update task', err);
		} finally {
			saving = false;
		}
	}

	async function snoozeOneDay() {
		if (saving || task.deleted) return;
		saving = true;
		const tomorrow = new Date(Date.now() + 24 * 60 * 60 * 1000).toISOString();
		try {
			overrideTask = await api.updateTask(task.id, { status: 'snoozed', snoozed_until: tomorrow });
		} catch (err) {
			console.error('Failed to snooze task', err);
		} finally {
			saving = false;
		}
	}
</script>

{#if task.deleted}
	<div class="rounded-xl border border-stone-200/70 bg-stone-100/60 px-3 py-2 text-xs text-stone-500 line-through dark:border-stone-800 dark:bg-stone-900/50 dark:text-stone-400">
		Task removed: {task.title}
	</div>
{:else}
	<div
		class="rounded-2xl border border-amber-200/90 bg-white/95 p-3 shadow-2xs dark:border-amber-500/30 dark:bg-[#1e1e1c]"
	>
		<div class="flex items-start gap-2.5">
			<button
				type="button"
				disabled={saving}
				onclick={toggleDone}
				aria-label={task.status === 'done' ? 'Mark task open' : 'Mark task done'}
				class="mt-0.5 shrink-0 text-amber-700 transition hover:scale-105 dark:text-amber-400"
			>
				{#if task.status === 'done'}
					<CheckCircle2 class="h-5 w-5 text-emerald-600 dark:text-emerald-400" />
				{:else}
					<Circle class="h-5 w-5" />
				{/if}
			</button>

			<div class="min-w-0 flex-1 space-y-1">
				<div class="flex flex-wrap items-center justify-between gap-2">
					<p
						class="text-sm font-semibold {task.status === 'done'
							? 'text-stone-400 line-through dark:text-stone-500'
							: 'text-stone-900 dark:text-stone-100'}"
					>
						{task.title}
					</p>
					<div class="flex items-center gap-1.5">
						{#if task.status !== 'done'}
							<button
								type="button"
								disabled={saving}
								onclick={snoozeOneDay}
								class="inline-flex items-center gap-1 rounded-full border border-stone-200 px-2 py-0.5 text-[11px] font-medium text-stone-600 transition hover:bg-stone-100 dark:border-stone-700 dark:text-stone-300 dark:hover:bg-stone-800"
							>
								<Clock class="h-3 w-3" />
								<span>Snooze 1d</span>
							</button>
						{/if}
						<a
							href="/tasks"
							class="rounded-full bg-stone-100 px-2 py-0.5 text-[11px] font-medium text-stone-600 transition hover:bg-stone-200 dark:bg-stone-800 dark:text-stone-300 dark:hover:bg-stone-700"
						>
							Tasks
						</a>
					</div>
				</div>

				{#if task.notes}
					<p class="text-xs text-stone-600 dark:text-stone-400">{task.notes}</p>
				{/if}

				<div class="flex flex-wrap items-center gap-1.5 pt-0.5 text-[11px] text-stone-500 dark:text-stone-400">
					{#if task.due_at}
						<span class="inline-flex items-center gap-1 rounded-full bg-amber-100/80 px-2 py-0.5 font-medium text-amber-900 dark:bg-amber-500/20 dark:text-amber-300">
							<Calendar class="h-3 w-3" />
							Due {formatShortDate(task.due_at)}
						</span>
					{/if}
					{#if task.recurrence}
						<span class="inline-flex items-center gap-1 rounded-full bg-stone-100 px-2 py-0.5 dark:bg-stone-800">
							<Repeat class="h-3 w-3" />
							{task.recurrence.replace(/_/g, ' ')}
						</span>
					{/if}
					<span class="inline-flex items-center gap-1 rounded-full bg-stone-100 px-2 py-0.5 dark:bg-stone-800">
						<Users class="h-3 w-3" />
						{task.assignee}
					</span>
					{#if task.visibility && task.visibility !== 'household'}
						<span class="rounded-full bg-violet-100 px-2 py-0.5 font-medium capitalize text-violet-900 dark:bg-violet-500/20 dark:text-violet-300">
							{task.visibility}
						</span>
					{/if}
				</div>
			</div>
		</div>
	</div>
{/if}
