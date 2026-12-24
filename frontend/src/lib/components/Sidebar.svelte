<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import {
		Check,
		CheckSquare,
		Layers,
		MessageSquare,
		Pencil,
		Plus,
		Settings,
		Shield,
		ShoppingCart,
		Sparkles,
		Trash2,
		UtensilsCrossed,
		X
	} from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type { ChatThread } from '$lib/api/types';
	import { confirmDialog } from '$lib/stores/confirm.svelte';
	import { toastStore } from '$lib/stores/toast.svelte';
	import { appState } from '$lib/stores/user.svelte';

	let { mobile = false }: { mobile?: boolean } = $props();

	let editingId = $state<string | null>(null);
	let editingTitle = $state<string>('');
	let deletingId = $state<string | null>(null);

	let activePath = $derived(page.url.pathname);
	let activeTabParam = $derived(page.url.searchParams.get('tab'));

	function closeIfMobile() {
		if (mobile) appState.mobileDrawerOpen = false;
	}

	function startNewChat() {
		closeIfMobile();
		goto('/');
	}

	function openThread(id: string) {
		closeIfMobile();
		goto(`/chat/${id}`);
	}

	function beginRename(thread: ChatThread, e: MouseEvent) {
		e.stopPropagation();
		editingId = thread.id;
		editingTitle = thread.title;
	}

	async function saveRename(threadId: string) {
		const trimmed = editingTitle.trim();
		editingId = null;
		if (!trimmed) return;
		try {
			const updated = await api.updateThread(threadId, { title: trimmed });
			appState.upsertThreadInList(updated);
			toastStore.success('Renamed chat');
		} catch (err) {
			toastStore.error(err instanceof Error ? err.message : 'Rename failed');
		}
	}

	async function handleDeleteThread(thread: ChatThread, e: MouseEvent) {
		e.stopPropagation();
		const ok = await confirmDialog.ask({
			title: 'Delete chat?',
			message: `Remove "${thread.title}" from your chat history? Any notes or files you saved from it stay safely in your Library.`,
			confirmLabel: 'Delete chat',
			destructive: true
		});
		if (!ok) return;
		deletingId = thread.id;
		try {
			await api.deleteThread(thread.id);
			appState.removeThreadFromList(thread.id);
			toastStore.success('Chat deleted');
			if (activePath === `/chat/${thread.id}`) {
				goto('/');
			}
		} catch (err) {
			toastStore.error(err instanceof Error ? err.message : 'Delete failed');
		} finally {
			deletingId = null;
		}
	}

	const coreNav = [
		{ href: '/', label: 'Today & Ask', icon: Sparkles },
		{ href: '/tasks', label: 'Tasks', icon: CheckSquare },
		{ href: '/lists', label: 'Lists', icon: ShoppingCart },
		{ href: '/vault', label: 'Vault & Contexts', icon: Layers },
		{ href: '/kitchen', label: 'Kitchen', icon: UtensilsCrossed }
	];

	function isNavActive(href: string): boolean {
		if (href === '/') return activePath === '/';
		if (href === '/lists') return activePath.startsWith('/lists') || (activePath === '/tasks' && activeTabParam === 'lists');
		if (href === '/tasks') return activePath === '/tasks' && activeTabParam !== 'lists';
		if (href === '/vault') {
			return (
				activePath.startsWith('/vault') ||
				activePath.startsWith('/timeline') ||
				activePath.startsWith('/library') ||
				activePath.startsWith('/directory')
			);
		}
		return activePath.startsWith(href);
	}
</script>

<aside
	class="flex h-full w-72 flex-col border-r border-stone-200/80 bg-[#f5f2ec] text-stone-800 dark:border-stone-800 dark:bg-[#191917] dark:text-stone-200"
>
	<!-- Top header -->
	<div class="flex items-center justify-between px-4 py-3.5">
		<a
			href="/"
			onclick={closeIfMobile}
			class="flex items-center gap-2.5 text-base font-semibold tracking-tight text-stone-900 dark:text-stone-100"
		>
			<span
				class="flex h-8 w-8 items-center justify-center rounded-xl bg-gradient-to-br from-amber-600 to-amber-800 text-amber-50 shadow-xs"
			>
				<Sparkles class="h-4 w-4" />
			</span>
			<span>Krakari</span>
		</a>
		{#if mobile}
			<button
				type="button"
				onclick={() => (appState.mobileDrawerOpen = false)}
				aria-label="Close menu"
				class="rounded-lg p-1.5 text-stone-500 hover:bg-stone-200/70 dark:text-stone-400 dark:hover:bg-stone-800"
			>
				<X class="h-5 w-5" />
			</button>
		{/if}
	</div>

	<!-- + New Chat -->
	<div class="px-3 pb-3">
		<button
			type="button"
			onclick={startNewChat}
			class="flex w-full items-center justify-center gap-2 rounded-xl bg-stone-900 px-3.5 py-2.5 text-sm font-medium text-stone-50 shadow-xs transition hover:bg-stone-800 active:scale-[0.99] dark:bg-amber-600 dark:text-stone-950 dark:hover:bg-amber-500"
		>
			<Plus class="h-4 w-4" />
			<span>New Chat</span>
		</button>
	</div>

	<!-- Primary Navigation -->
	<nav aria-label="Primary sections" class="space-y-0.5 px-2 pb-3">
		{#each coreNav as item (item.href)}
			{@const isActive = isNavActive(item.href)}
			{@const Icon = item.icon}
			<a
				href={item.href}
				onclick={closeIfMobile}
				class="flex items-center gap-2.5 rounded-lg px-3 py-1.5 text-sm font-medium transition {isActive
					? 'bg-stone-200/90 text-stone-950 dark:bg-stone-800 dark:text-stone-50'
					: 'text-stone-600 hover:bg-stone-200/50 hover:text-stone-900 dark:text-stone-400 dark:hover:bg-stone-800/60 dark:hover:text-stone-100'}"
			>
				<Icon class="h-4 w-4 shrink-0" />
				<span>{item.label}</span>
			</a>
		{/each}
	</nav>

	<div class="mx-3 border-t border-stone-200/80 dark:border-stone-800"></div>

	<!-- Chat History Header + Household toggle -->
	<div class="flex items-center justify-between px-4 pt-3 pb-1.5">
		<span class="text-[11px] font-semibold tracking-wider text-stone-500 uppercase dark:text-stone-400">
			{appState.currentUser}'s Chats
		</span>
		<button
			type="button"
			onclick={() => appState.toggleIncludeShared()}
			class="rounded-full px-2 py-0.5 text-[11px] font-medium transition {appState.includeShared
				? 'bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300'
				: 'text-stone-500 hover:bg-stone-200/70 dark:text-stone-400 dark:hover:bg-stone-800'}"
			title="Toggle shared household threads"
		>
			{appState.includeShared ? 'Household On' : '+ Household'}
		</button>
	</div>

	<!-- Thread List -->
	<div class="flex-1 space-y-0.5 overflow-y-auto px-2 pb-3">
		{#if appState.threadsLoading && appState.threads.length === 0}
			<div class="space-y-2 px-2 py-2">
				{#each [1, 2, 3] as n (n)}
					<div class="h-8 animate-pulse rounded-lg bg-stone-200/70 dark:bg-stone-800/70"></div>
				{/each}
			</div>
		{:else if appState.threads.length === 0}
			<p class="px-3 py-4 text-xs text-stone-500 dark:text-stone-400">
				No saved chats for {appState.currentUser} yet. Ask a question to start one.
			</p>
		{:else}
			{#each appState.threads as thread (thread.id)}
				{@const isCurrent = activePath === `/chat/${thread.id}`}
				<div
					class="group relative flex items-center rounded-lg transition {isCurrent
						? 'bg-stone-200/90 text-stone-950 dark:bg-stone-800 dark:text-stone-50'
						: 'text-stone-700 hover:bg-stone-200/50 dark:text-stone-300 dark:hover:bg-stone-800/60'}"
				>
					{#if editingId === thread.id}
						<form
							onsubmit={(e) => {
								e.preventDefault();
								saveRename(thread.id);
							}}
							class="flex w-full items-center gap-1 px-2 py-1"
						>
							<input
								type="text"
								bind:value={editingTitle}
								class="min-w-0 flex-1 rounded bg-white px-2 py-1 text-xs text-stone-900 ring-1 ring-amber-500 outline-none dark:bg-stone-900 dark:text-stone-100"
								onkeydown={(e) => {
									if (e.key === 'Escape') editingId = null;
								}}
							/>
							<button
								type="submit"
								aria-label="Save title"
								class="rounded p-1 text-emerald-700 hover:bg-emerald-100 dark:text-emerald-400 dark:hover:bg-emerald-950"
							>
								<Check class="h-3.5 w-3.5" />
							</button>
						</form>
					{:else}
						<button
							type="button"
							onclick={() => openThread(thread.id)}
							class="flex min-w-0 flex-1 items-center gap-2 px-3 py-2 text-left text-sm"
						>
							<MessageSquare class="h-3.5 w-3.5 shrink-0 opacity-60" />
							<span class="truncate">{thread.title}</span>
							{#if thread.owner_user !== appState.currentUser}
								<span
									class="shrink-0 rounded bg-stone-300/60 px-1.5 py-0.5 text-[10px] dark:bg-stone-700"
								>
									{thread.owner_user}
								</span>
							{/if}
						</button>
						{#if thread.owner_user.toLowerCase() === appState.currentUser.toLowerCase()}
							<div
								class="flex shrink-0 items-center gap-0.5 pr-1.5 opacity-100 transition md:opacity-0 md:group-hover:opacity-100"
							>
								<button
									type="button"
									onclick={(e) => beginRename(thread, e)}
									aria-label="Rename chat"
									class="rounded p-1 text-stone-500 hover:bg-stone-300/60 hover:text-stone-800 dark:text-stone-400 dark:hover:bg-stone-700 dark:hover:text-stone-100"
								>
									<Pencil class="h-3.5 w-3.5" />
								</button>
								<button
									type="button"
									disabled={deletingId === thread.id}
									onclick={(e) => handleDeleteThread(thread, e)}
									aria-label="Delete chat"
									class="rounded p-1 text-stone-500 hover:bg-red-100 hover:text-red-700 dark:text-stone-400 dark:hover:bg-red-950/70 dark:hover:text-red-400"
								>
									<Trash2 class="h-3.5 w-3.5" />
								</button>
							</div>
						{/if}
					{/if}
				</div>
			{/each}
		{/if}
	</div>

	<!-- Pinned Settings Footer -->
	<div class="space-y-1 border-t border-stone-200/80 p-2 dark:border-stone-800">
		{#if appState.isAdmin}
			<a
				href="/admin"
				onclick={closeIfMobile}
				class="flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition {activePath.startsWith('/admin')
					? 'bg-stone-200/90 text-stone-950 dark:bg-stone-800 dark:text-stone-50'
					: 'text-stone-600 hover:bg-stone-200/50 hover:text-stone-900 dark:text-stone-400 dark:hover:bg-stone-800/60 dark:hover:text-stone-100'}"
			>
				<Shield class="h-4 w-4 shrink-0" />
				<span>Admin Portal</span>
			</a>
		{/if}
		<a
			href="/settings"
			onclick={closeIfMobile}
			class="flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition {activePath.startsWith('/settings')
				? 'bg-stone-200/90 text-stone-950 dark:bg-stone-800 dark:text-stone-50'
				: 'text-stone-600 hover:bg-stone-200/50 hover:text-stone-900 dark:text-stone-400 dark:hover:bg-stone-800/60 dark:hover:text-stone-100'}"
		>
			<Settings class="h-4 w-4 shrink-0" />
			<span>User Settings</span>
		</a>
	</div>
</aside>
