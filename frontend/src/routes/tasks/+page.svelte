<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import {
		Calendar,
		Check,
		CheckCircle2,
		CheckSquare,
		Circle,
		Clock,
		ListTodo,
		Lock,
		Pencil,
		Plus,
		Repeat,
		Shield,
		Trash2,
		Users
	} from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import ListsPanel from '$lib/components/ListsPanel.svelte';
	import type { TaskItem, VisibilityScope } from '$lib/api/types';
	import { appState } from '$lib/stores/user.svelte';
	import { formatShortDate } from '$lib/utils/markdown';

	let mainTab = $state<'tasks' | 'lists'>('tasks');

	$effect(() => {
		const tabParam = page.url.searchParams.get('tab');
		if (tabParam === 'lists') {
			goto('/lists', { replaceState: true });
		}
		mainTab = 'tasks';
	});

	let tasks = $state<TaskItem[]>([]);
	let loading = $state(true);
	let statusTab = $state<'active' | 'done'>('active');
	let scopeFilter = $state<string>('all');
	let errorMsg = $state<string | null>(null);

	// Quick-add form state
	let newTitle = $state('');
	let newNotes = $state('');
	let newDueDate = $state('');
	let newAssignee = $state('Household');
	let newVisibility = $state<VisibilityScope>('household');
	let newPriority = $state<'low' | 'normal' | 'high'>('normal');
	let newRecurrence = $state('');
	let showExtra = $state(false);
	let creating = $state(false);

	// Expandable checklist state
	let expandedTaskId = $state<string | null>(null);
	let newSubstepText = $state('');

	// Inline task editor state
	let editingTaskId = $state<string | null>(null);
	let editTitle = $state('');
	let editNotes = $state('');
	let editDueDate = $state('');
	let editAssignee = $state('Household');
	let editVisibility = $state<VisibilityScope>('household');
	let editPriority = $state<'low' | 'normal' | 'high'>('normal');
	let editRecurrence = $state('');
	let savingEdit = $state(false);

	function startEditTask(task: TaskItem) {
		editingTaskId = task.id;
		editTitle = task.title;
		editNotes = task.notes || '';
		editDueDate = task.due_at ? task.due_at.slice(0, 10) : '';
		editAssignee = task.assignee || 'Household';
		editVisibility = task.visibility || 'household';
		editPriority = task.priority || 'normal';
		editRecurrence = task.recurrence || '';
	}

	async function saveEditTask(e: Event) {
		e.preventDefault();
		if (!editingTaskId || !editTitle.trim() || savingEdit) return;
		savingEdit = true;
		errorMsg = null;
		try {
			const updated = await api.updateTask(editingTaskId, {
				title: editTitle.trim(),
				notes: editNotes.trim() || null,
				due_at: editDueDate ? `${editDueDate}T17:00:00Z` : null,
				clear_due_at: !editDueDate,
				assignee: editAssignee,
				visibility: editVisibility,
				priority: editPriority,
				recurrence: editRecurrence || null
			});
			tasks = tasks.map((t) => (t.id === updated.id ? updated : t));
			editingTaskId = null;
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to update task';
		} finally {
			savingEdit = false;
		}
	}

	async function loadTasks() {
		loading = true;
		errorMsg = null;
		try {
			tasks = await api.listTasks({
				status: statusTab,
				scope: scopeFilter === 'all' ? undefined : scopeFilter
			});
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to load tasks';
		} finally {
			loading = false;
		}
	}

	$effect(() => {
		void appState.currentUser;
		void statusTab;
		void scopeFilter;
		loadTasks();
	});

	async function handleCreate(e: Event) {
		e.preventDefault();
		if (!newTitle.trim() || creating) return;
		creating = true;
		errorMsg = null;
		try {
			await api.createTask({
				title: newTitle.trim(),
				notes: newNotes.trim() || undefined,
				due_at: newDueDate ? `${newDueDate}T17:00:00Z` : undefined,
				assignee: newAssignee,
				visibility: newVisibility,
				priority: newPriority,
				recurrence: newRecurrence || undefined
			});
			newTitle = '';
			newNotes = '';
			newDueDate = '';
			newRecurrence = '';
			newPriority = 'normal';
			showExtra = false;
			await loadTasks();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to create task';
		} finally {
			creating = false;
		}
	}

	async function toggleDone(task: TaskItem) {
		const nextStatus = task.status === 'done' ? 'open' : 'done';
		try {
			await api.updateTask(task.id, { status: nextStatus });
			await loadTasks();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to update task';
		}
	}

	async function snoozeTask(task: TaskItem, days: number) {
		const target = new Date(Date.now() + days * 24 * 60 * 60 * 1000).toISOString();
		try {
			await api.updateTask(task.id, { status: 'snoozed', snoozed_until: target });
			await loadTasks();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to snooze task';
		}
	}

	async function unsnoozeTask(task: TaskItem) {
		try {
			await api.updateTask(task.id, { status: 'open' });
			await loadTasks();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to wake task';
		}
	}

	async function removeTask(task: TaskItem) {
		try {
			await api.deleteTask(task.id);
			tasks = tasks.filter((t) => t.id !== task.id);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to delete task';
		}
	}

	async function toggleSubstep(task: TaskItem, idx: number) {
		const updated = (task.checklist || []).map((item, i) =>
			i === idx ? { ...item, done: !item.done } : item
		);
		try {
			const res = await api.updateTask(task.id, { checklist: updated });
			tasks = tasks.map((t) => (t.id === task.id ? res : t));
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to update checklist';
		}
	}

	async function addSubstep(task: TaskItem) {
		const text = newSubstepText.trim();
		if (!text) return;
		const updated = [...(task.checklist || []), { text, done: false }];
		newSubstepText = '';
		try {
			const res = await api.updateTask(task.id, { checklist: updated });
			tasks = tasks.map((t) => (t.id === task.id ? res : t));
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to add substep';
		}
	}

	let dueTasks = $derived(tasks.filter((t) => t.status === 'open' && Boolean(t.due_at)));
	let openBacklog = $derived(tasks.filter((t) => t.status === 'open' && !t.due_at));
	let snoozedTasks = $derived(tasks.filter((t) => t.status === 'snoozed'));
	let doneTasks = $derived(tasks.filter((t) => t.status === 'done'));

	let circleOptions = $derived(
		appState.availableCircles.filter(
			(c) => c === 'household' || c === 'private' || appState.currentUserCircles.includes(c)
		)
	);

	function isOverdue(iso: string | null): boolean {
		if (!iso) return false;
		return new Date(iso).getTime() < Date.now();
	}
</script>

<div class="flex-1 overflow-y-auto px-4 py-6 md:px-8">
	<div class="mx-auto max-w-4xl space-y-5">
		<!-- Header -->
		<div class="flex flex-wrap items-center justify-between gap-3">
			<div>
				<h1 class="flex items-center gap-2 text-2xl font-semibold tracking-tight text-stone-900 dark:text-stone-100">
					{#if mainTab === 'lists'}
						<ListTodo class="h-6 w-6 text-amber-600 dark:text-amber-400" />
						<span>Lists</span>
					{:else}
						<CheckSquare class="h-6 w-6 text-amber-600 dark:text-amber-400" />
						<span>Tasks</span>
					{/if}
				</h1>
				<p class="mt-0.5 text-sm text-stone-500 dark:text-stone-400">
					{#if mainTab === 'lists'}
						Running shopping, errands &amp; packing lists (Groceries, Costco, Home Depot).
					{:else}
						Deadlines, reminders &amp; open loops across your household.
					{/if}
				</p>
			</div>

			{#if mainTab === 'tasks'}
				<div class="flex flex-wrap items-center gap-2">
					<div class="inline-flex rounded-full border border-stone-200 bg-stone-100/80 p-0.5 text-xs font-medium dark:border-stone-800 dark:bg-stone-900">
						<button
							type="button"
							onclick={() => (statusTab = 'active')}
							class="rounded-full px-3 py-1 transition {statusTab === 'active'
								? 'bg-white text-stone-900 shadow-2xs dark:bg-stone-800 dark:text-stone-100'
								: 'text-stone-500 hover:text-stone-800 dark:text-stone-400'}"
						>
							Open
						</button>
						<button
							type="button"
							onclick={() => (statusTab = 'done')}
							class="rounded-full px-3 py-1 transition {statusTab === 'done'
								? 'bg-white text-stone-900 shadow-2xs dark:bg-stone-800 dark:text-stone-100'
								: 'text-stone-500 hover:text-stone-800 dark:text-stone-400'}"
						>
							Completed
						</button>
					</div>
				</div>
			{/if}
		</div>

		{#if mainTab === 'lists'}
			<ListsPanel />
		{:else}

		<!-- Quick-Add Task Form -->
		<form
			onsubmit={handleCreate}
			class="rounded-2xl border border-stone-200/90 bg-white p-3.5 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]"
		>
			<div class="flex flex-wrap items-center gap-2">
				<input
					type="text"
					bind:value={newTitle}
					placeholder="What needs attention? (e.g. Plan summer trip, Follow up on roof quote…)"
					class="min-w-56 flex-1 rounded-xl border border-stone-200 bg-stone-50/70 px-3 py-2 text-sm text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
				/>
				<input
					type="date"
					bind:value={newDueDate}
					aria-label="Due date"
					class="rounded-xl border border-stone-200 bg-stone-50/70 px-2.5 py-2 text-xs text-stone-700 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
				/>
				<button
					type="button"
					onclick={() => (showExtra = !showExtra)}
					class="rounded-xl border border-stone-200 px-2.5 py-2 text-xs font-medium text-stone-600 transition hover:bg-stone-100 dark:border-stone-700 dark:text-stone-300 dark:hover:bg-stone-800"
				>
					{showExtra ? 'Less' : 'Options'}
				</button>
				<button
					type="submit"
					disabled={creating || !newTitle.trim()}
					class="inline-flex items-center gap-1.5 rounded-xl bg-stone-900 px-3.5 py-2 text-xs font-medium text-stone-50 transition hover:bg-stone-800 disabled:opacity-50 dark:bg-amber-600 dark:text-stone-950 dark:hover:bg-amber-500"
				>
					<Plus class="h-4 w-4" />
					<span>Add</span>
				</button>
			</div>

			{#if showExtra}
				<div class="mt-3 grid gap-2.5 border-t border-stone-200/70 pt-3 sm:grid-cols-4 dark:border-stone-800">
					<label class="space-y-1 text-xs">
						<span class="font-medium text-stone-500 dark:text-stone-400">Assignee</span>
						<select
							bind:value={newAssignee}
							class="w-full rounded-lg border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs text-stone-800 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
						>
							<option value="Household">Household</option>
							{#each appState.profiles as p (p)}
								<option value={p}>{p}</option>
							{/each}
						</select>
					</label>

					<label class="space-y-1 text-xs">
						<span class="font-medium text-stone-500 dark:text-stone-400">Circle</span>
						<select
							bind:value={newVisibility}
							class="w-full rounded-lg border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs capitalize text-stone-800 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
						>
							{#each circleOptions as c (c)}
								<option value={c}>{c}</option>
							{/each}
						</select>
					</label>

					<label class="space-y-1 text-xs">
						<span class="font-medium text-stone-500 dark:text-stone-400">Priority</span>
						<select
							bind:value={newPriority}
							class="w-full rounded-lg border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs text-stone-800 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
						>
							<option value="normal">Normal</option>
							<option value="high">High</option>
							<option value="low">Low</option>
						</select>
					</label>

					<label class="space-y-1 text-xs">
						<span class="font-medium text-stone-500 dark:text-stone-400">Repeat</span>
						<select
							bind:value={newRecurrence}
							class="w-full rounded-lg border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs text-stone-800 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
						>
							<option value="">One-time</option>
							<option value="weekly">Weekly</option>
							<option value="monthly">Monthly</option>
							<option value="every_90_days">Every 90 days</option>
							<option value="yearly">Yearly</option>
						</select>
					</label>

					<div class="sm:col-span-4">
						<input
							type="text"
							bind:value={newNotes}
							placeholder="Optional notes or context…"
							class="w-full rounded-lg border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs text-stone-800 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
						/>
					</div>
				</div>
			{/if}
		</form>

		<!-- Scope Filter Pills -->
		<div class="flex flex-wrap gap-1.5">
			{#each ['all', 'mine', ...circleOptions] as scope (scope)}
				<button
					type="button"
					onclick={() => (scopeFilter = scope)}
					class="rounded-full border px-3 py-1 text-xs font-medium capitalize transition {scopeFilter === scope
						? 'border-amber-400 bg-amber-100/90 text-amber-950 dark:border-amber-500/50 dark:bg-amber-500/20 dark:text-amber-200'
						: 'border-stone-200 bg-white text-stone-600 hover:bg-stone-100 dark:border-stone-800 dark:bg-[#1d1d1b] dark:text-stone-300 dark:hover:bg-stone-800'}"
				>
					{scope === 'all' ? 'All Visible' : scope === 'mine' ? `For ${appState.currentUser}` : scope}
				</button>
			{/each}
		</div>

		{#if errorMsg}
			<div class="rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs text-red-800 dark:border-red-900/50 dark:bg-red-950/40 dark:text-red-300">
				{errorMsg}
			</div>
		{/if}

		{#if loading && tasks.length === 0}
			<div class="space-y-2.5">
				{#each [1, 2, 3] as n (n)}
					<div class="h-16 animate-pulse rounded-2xl bg-stone-200/70 dark:bg-stone-800/70"></div>
				{/each}
			</div>
		{:else if tasks.length === 0}
			<div class="rounded-2xl border border-dashed border-stone-300 bg-white/60 p-8 text-center dark:border-stone-800 dark:bg-[#1a1a18]">
				<CheckCircle2 class="mx-auto h-8 w-8 text-stone-400" />
				<p class="mt-2 text-sm font-medium text-stone-700 dark:text-stone-300">
					{statusTab === 'done' ? 'No completed tasks yet.' : 'All caught up — no open tasks here.'}
				</p>
				<p class="mt-1 text-xs text-stone-500 dark:text-stone-400">
					Add a task above, or tell Chat something like "I need to plan out our summer trip by March".
				</p>
			</div>
		{:else}
			{#snippet taskList(heading: string, list: TaskItem[])}
				{#if list.length > 0}
					<section class="space-y-2">
						<h2 class="text-xs font-semibold tracking-wider text-stone-500 uppercase dark:text-stone-400">
							{heading} ({list.length})
						</h2>
						<div class="space-y-2">
							{#each list as task (task.id)}
								{@const expanded = expandedTaskId === task.id}
								<div
									class="rounded-2xl border border-stone-200/80 bg-white p-3.5 shadow-2xs transition dark:border-stone-800 dark:bg-[#1d1d1b]"
								>
									{#if editingTaskId === task.id}
										<form onsubmit={saveEditTask} class="space-y-2.5">
											<div class="grid gap-2 sm:grid-cols-3">
												<input
													type="text"
													required
													bind:value={editTitle}
													placeholder="Task title"
													class="rounded-xl border border-stone-200 bg-stone-50 px-3 py-1.5 text-sm outline-none focus:border-amber-500 sm:col-span-2 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
												/>
												<input
													type="date"
													bind:value={editDueDate}
													aria-label="Due date"
													class="rounded-xl border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs text-stone-700 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
												/>
											</div>
											<div class="grid gap-2 sm:grid-cols-4">
												<select
													bind:value={editAssignee}
													class="rounded-lg border border-stone-200 bg-stone-50 px-2 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
												>
													<option value="Household">Household</option>
													{#each appState.profiles as p (p)}
														<option value={p}>{p}</option>
													{/each}
												</select>
												<select
													bind:value={editVisibility}
													class="rounded-lg border border-stone-200 bg-stone-50 px-2 py-1.5 text-xs capitalize dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
												>
													{#each circleOptions as c (c)}
														<option value={c}>{c}</option>
													{/each}
												</select>
												<select
													bind:value={editPriority}
													class="rounded-lg border border-stone-200 bg-stone-50 px-2 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
												>
													<option value="normal">Normal</option>
													<option value="high">High</option>
													<option value="low">Low</option>
												</select>
												<select
													bind:value={editRecurrence}
													class="rounded-lg border border-stone-200 bg-stone-50 px-2 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
												>
													<option value="">One-time</option>
													<option value="weekly">Weekly</option>
													<option value="monthly">Monthly</option>
													<option value="every_90_days">Every 90 days</option>
													<option value="yearly">Yearly</option>
												</select>
											</div>
											<input
												type="text"
												bind:value={editNotes}
												placeholder="Notes (optional)"
												class="w-full rounded-lg border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
											/>
											<div class="flex justify-end gap-1.5">
												<button
													type="button"
													onclick={() => (editingTaskId = null)}
													class="rounded-lg px-3 py-1 text-xs text-stone-500 hover:bg-stone-100 dark:hover:bg-stone-800"
												>
													Cancel
												</button>
												<button
													type="submit"
													disabled={savingEdit || !editTitle.trim()}
													class="rounded-lg bg-stone-900 px-3.5 py-1 text-xs font-medium text-white disabled:opacity-50 dark:bg-amber-600 dark:text-stone-950"
												>
													{savingEdit ? 'Saving…' : 'Save'}
												</button>
											</div>
										</form>
									{:else}
									<div class="flex items-start gap-3">
										<button
											type="button"
											onclick={() => toggleDone(task)}
											aria-label={task.status === 'done' ? 'Reopen task' : 'Complete task'}
											class="mt-0.5 shrink-0 text-stone-400 transition hover:text-emerald-600 dark:hover:text-emerald-400"
										>
											{#if task.status === 'done'}
												<CheckCircle2 class="h-5 w-5 text-emerald-600 dark:text-emerald-400" />
											{:else}
												<Circle class="h-5 w-5" />
											{/if}
										</button>

										<div class="min-w-0 flex-1">
											<div class="flex flex-wrap items-start justify-between gap-2">
												<button
													type="button"
													onclick={() => (expandedTaskId = expanded ? null : task.id)}
													class="text-left text-sm font-medium {task.status === 'done'
														? 'text-stone-400 line-through dark:text-stone-500'
														: 'text-stone-900 dark:text-stone-100'}"
												>
													{task.title}
												</button>

												<div class="flex shrink-0 items-center gap-1">
													{#if task.status === 'open'}
														<button
															type="button"
															onclick={() => snoozeTask(task, 1)}
															class="rounded-lg px-2 py-1 text-[11px] font-medium text-stone-500 transition hover:bg-stone-100 hover:text-stone-800 dark:text-stone-400 dark:hover:bg-stone-800"
														>
															+1d
														</button>
														<button
															type="button"
															onclick={() => snoozeTask(task, 7)}
															class="rounded-lg px-2 py-1 text-[11px] font-medium text-stone-500 transition hover:bg-stone-100 hover:text-stone-800 dark:text-stone-400 dark:hover:bg-stone-800"
														>
															+1w
														</button>
													{:else if task.status === 'snoozed'}
														<button
															type="button"
															onclick={() => unsnoozeTask(task)}
															class="rounded-lg bg-amber-100/80 px-2 py-1 text-[11px] font-medium text-amber-900 hover:bg-amber-200/80 dark:bg-amber-500/20 dark:text-amber-300"
														>
															Wake
														</button>
													{/if}
													<button
														type="button"
														onclick={() => startEditTask(task)}
														aria-label="Edit task"
														class="rounded-lg p-1 text-stone-400 transition hover:bg-amber-50 hover:text-amber-700 dark:hover:bg-amber-950/40 dark:hover:text-amber-400"
													>
														<Pencil class="h-3.5 w-3.5" />
													</button>
													<button
														type="button"
														onclick={() => removeTask(task)}
														aria-label="Delete task"
														class="rounded-lg p-1 text-stone-400 transition hover:bg-red-50 hover:text-red-600 dark:hover:bg-red-950/50 dark:hover:text-red-400"
													>
														<Trash2 class="h-3.5 w-3.5" />
													</button>
												</div>
											</div>

											{#if task.notes}
												<p class="mt-0.5 text-xs text-stone-500 dark:text-stone-400">{task.notes}</p>
											{/if}

											<div class="mt-2 flex flex-wrap items-center gap-1.5 text-[11px]">
												{#if task.due_at}
													<span
														class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-medium {task.status !== 'done' && isOverdue(task.due_at)
															? 'bg-red-100 text-red-800 dark:bg-red-500/20 dark:text-red-300'
															: 'bg-amber-100/80 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300'}"
													>
														<Calendar class="h-3 w-3" />
														Due {formatShortDate(task.due_at)}
													</span>
												{/if}
												{#if task.status === 'snoozed' && task.snoozed_until}
													<span class="inline-flex items-center gap-1 rounded-full bg-stone-100 px-2 py-0.5 text-stone-600 dark:bg-stone-800 dark:text-stone-300">
														<Clock class="h-3 w-3" />
														Snoozed until {formatShortDate(task.snoozed_until)}
													</span>
												{/if}
												{#if task.recurrence}
													<span class="inline-flex items-center gap-1 rounded-full bg-stone-100 px-2 py-0.5 text-stone-600 dark:bg-stone-800 dark:text-stone-300">
														<Repeat class="h-3 w-3" />
														{task.recurrence.replace(/_/g, ' ')}
													</span>
												{/if}
												<span class="inline-flex items-center gap-1 rounded-full bg-stone-100 px-2 py-0.5 text-stone-600 dark:bg-stone-800 dark:text-stone-300">
													<Users class="h-3 w-3" />
													{task.assignee}
												</span>
												{#if task.visibility === 'private'}
													<span class="inline-flex items-center gap-1 rounded-full bg-stone-200/80 px-2 py-0.5 text-stone-700 dark:bg-stone-800 dark:text-stone-300">
														<Lock class="h-3 w-3" />
														Private
													</span>
												{:else if task.visibility !== 'household'}
													<span class="inline-flex items-center gap-1 rounded-full bg-violet-100 px-2 py-0.5 capitalize text-violet-900 dark:bg-violet-500/20 dark:text-violet-300">
														<Shield class="h-3 w-3" />
														{task.visibility}
													</span>
												{/if}
												{#if task.checklist && task.checklist.length > 0}
													<span class="rounded-full bg-stone-100 px-2 py-0.5 text-stone-600 dark:bg-stone-800 dark:text-stone-300">
														{task.checklist.filter((c) => c.done).length}/{task.checklist.length} steps
													</span>
												{/if}
											</div>

											{#if expanded || (task.checklist && task.checklist.length > 0)}
												<div class="mt-2.5 space-y-1.5 border-t border-stone-100 pt-2.5 dark:border-stone-800/80">
													{#each task.checklist || [] as step, idx (`${task.id}-${idx}`)}
														<button
															type="button"
															onclick={() => toggleSubstep(task, idx)}
															class="flex w-full items-center gap-2 text-left text-xs text-stone-700 hover:text-stone-950 dark:text-stone-300 dark:hover:text-stone-100"
														>
															<span
																class="flex h-4 w-4 shrink-0 items-center justify-center rounded border {step.done
																	? 'border-emerald-600 bg-emerald-600 text-white'
																	: 'border-stone-300 dark:border-stone-600'}"
															>
																{#if step.done}
																	<Check class="h-3 w-3" />
																{/if}
															</span>
															<span class={step.done ? 'text-stone-400 line-through' : ''}>{step.text}</span>
														</button>
													{/each}
													{#if expanded}
														<form
															onsubmit={(e) => {
																e.preventDefault();
																addSubstep(task);
															}}
															class="flex items-center gap-1.5 pt-1"
														>
															<input
																type="text"
																bind:value={newSubstepText}
																placeholder="Add a step…"
																class="flex-1 rounded-lg border border-stone-200 bg-stone-50 px-2.5 py-1 text-xs outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
															/>
															<button
																type="submit"
																class="rounded-lg bg-stone-200/80 px-2.5 py-1 text-xs font-medium text-stone-800 hover:bg-stone-300/80 dark:bg-stone-800 dark:text-stone-200"
															>
																Add step
															</button>
														</form>
													{/if}
												</div>
											{/if}
										</div>
									</div>
									{/if}
								</div>
							{/each}
						</div>
					</section>
				{/if}
			{/snippet}

			{#if statusTab === 'active'}
				{@render taskList('With Deadlines', dueTasks)}
				{@render taskList('Open / Backlog', openBacklog)}
				{@render taskList('Snoozed', snoozedTasks)}
			{:else}
				{@render taskList('Completed', doneTasks)}
			{/if}
		{/if}
		{/if}
	</div>
</div>
