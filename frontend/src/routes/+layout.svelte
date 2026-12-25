<script lang="ts">
	import '../app.css';
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import {
		Check,
		CheckSquare,
		ChevronDown,
		Layers,
		Loader2,
		LogOut,
		Menu,
		Moon,
		PanelLeftClose,
		PanelLeftOpen,
		Plus,
		Settings,
		ShoppingCart,
		Sparkles,
		Sun,
		User,
		UtensilsCrossed
	} from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import AuthGate from '$lib/components/AuthGate.svelte';
	import BottomSheet from '$lib/components/BottomSheet.svelte';
	import ConfirmDialog from '$lib/components/ConfirmDialog.svelte';
	import DevBanner from '$lib/components/DevBanner.svelte';
	import OmniComposer from '$lib/components/OmniComposer.svelte';
	import Sidebar from '$lib/components/Sidebar.svelte';
	import SourceDrawer from '$lib/components/SourceDrawer.svelte';
	import ToastHost from '$lib/components/ToastHost.svelte';
	import UploadActivityPill from '$lib/components/UploadActivityPill.svelte';
	import type { ComposerDraftPayload } from '$lib/composer/types';
	import { toastStore } from '$lib/stores/toast.svelte';
	import { appState } from '$lib/stores/user.svelte';
	import { safeHttpUrl } from '$lib/utils/markdown';

	let { children } = $props();

	let activePath = $derived(page.url.pathname);
	let safeLogoutUrl = $derived(safeHttpUrl(appState.logoutUrl));
	let mobileCaptureSheetOpen = $state(false);
	let profileMenuOpen = $state(false);
	let globalComposerBusy = $state(false);
	let globalComposerStatus = $state<string | null>(null);

	let showGlobalComposer = $derived(
		activePath !== '/' &&
			!activePath.startsWith('/chat/') &&
			!activePath.startsWith('/settings') &&
			!activePath.startsWith('/admin') &&
			!activePath.startsWith('/share')
	);

	let globalPlaceholder = $derived.by(() => {
		if (activePath.startsWith('/kitchen')) {
			return "Drop a circular or cookbook photo, paste a recipe URL, or ask 'Plan 4 dinners from deals'…";
		}
		if (activePath.startsWith('/tasks')) {
			return 'Add a task, set a reminder, or add items to Groceries / Costco…';
		}
		return 'Ask anything, drop photos/PDFs/circulars, or share an update…';
	});

	async function handleGlobalComposerSubmit(payload: ComposerDraftPayload) {
		if (globalComposerBusy) return;
		const files = payload.files?.length ? payload.files : payload.file ? [payload.file] : [];
		const isDirect =
			files.length > 0 ||
			payload.saveVerbatim ||
			payload.mode === 'note' ||
			Boolean(payload.domain && payload.domain !== 'household');

		globalComposerBusy = true;
		globalComposerStatus =
			payload.domain === 'kitchen_deals'
				? 'Extracting store deals from circular…'
				: files.length > 0
					? `Classifying & uploading ${files.length} file${files.length === 1 ? '' : 's'}…`
					: 'Thinking…';

		try {
			const thread = await api.createThread({
				title: 'New Chat',
				tuning_context:
					payload.tuning && Object.keys(payload.tuning).length > 0 ? { ...payload.tuning } : {}
			});

			if (isDirect) {
				const isSingleImage = files.length === 1 && files[0].type.startsWith('image/');
				const turn = await api.captureInThread(thread.id, {
					files,
					text: payload.text || undefined,
					title: files.length === 1 && !isSingleImage && payload.text ? payload.text : undefined,
					caption:
						files.length > 1 && payload.text
							? payload.text
							: isSingleImage && payload.text
								? payload.text
								: undefined,
					category: payload.category || undefined,
					entities: payload.entities.length > 0 ? payload.entities : undefined,
					doc_date: payload.noteDate ? `${payload.noteDate}T12:00:00Z` : undefined,
					visibility: payload.visibility,
					domain: payload.domain
				});
				appState.upsertThreadInList(turn.thread);
				appState.refreshEntities();
				appState.notifyRecordsChanged();
				if (files.length > 0) {
					mobileCaptureSheetOpen = false;
					toastStore.success(
						`Queued ${files.length} file${files.length === 1 ? '' : 's'} in background — track progress in the top bar`,
						{
							durationMs: 5000,
							action: { label: 'View in Chat', href: `/chat/${turn.thread.id}` }
						}
					);
				} else {
					mobileCaptureSheetOpen = false;
					await goto(`/chat/${turn.thread.id}`);
				}
			} else {
				const turn = await api.sendThreadMessage(thread.id, payload.text.trim(), payload.tuning);
				appState.upsertThreadInList(turn.thread);
				appState.refreshEntities();
				appState.notifyRecordsChanged();
				mobileCaptureSheetOpen = false;
				await goto(`/chat/${turn.thread.id}`);
			}
		} catch (err) {
			toastStore.error(
				err instanceof Error ? err.message : 'Something went wrong while talking to Krakari.'
			);
		} finally {
			globalComposerBusy = false;
			globalComposerStatus = null;
		}
	}

	onMount(() => {
		appState.init();
	});

	$effect(() => {
		void activePath;
		mobileCaptureSheetOpen = false;
		profileMenuOpen = false;
	});

	function handleGlobalKeydown(e: KeyboardEvent) {
		if (e.key === 'Escape') {
			if (mobileCaptureSheetOpen) mobileCaptureSheetOpen = false;
			if (profileMenuOpen) profileMenuOpen = false;
			if (appState.mobileDrawerOpen) appState.mobileDrawerOpen = false;
		}
	}

	async function handleSwitchProfile(profile: string) {
		profileMenuOpen = false;
		await appState.switchUser(profile);
		if (activePath.startsWith('/chat/')) {
			goto('/');
		}
	}

	const mobileCoreTabs = [
		{ href: '/', label: 'Today', icon: Sparkles },
		{ href: '/tasks', label: 'Tasks', icon: CheckSquare },
		{ href: '/lists', label: 'Lists', icon: ShoppingCart },
		{ href: '/vault', label: 'Vault', icon: Layers },
		{ href: '/kitchen', label: 'Kitchen', icon: UtensilsCrossed }
	];

	function isMobileTabActive(href: string): boolean {
		const tabParam = page.url.searchParams.get('tab');
		if (href === '/') return activePath === '/' || activePath.startsWith('/chat/');
		if (href === '/lists') return activePath.startsWith('/lists') || (activePath === '/tasks' && tabParam === 'lists');
		if (href === '/tasks') return activePath === '/tasks' && tabParam !== 'lists';
		if (href === '/vault') {
			return (
				activePath.startsWith('/vault') ||
				activePath.startsWith('/directory') ||
				activePath.startsWith('/timeline') ||
				activePath.startsWith('/library')
			);
		}
		return activePath.startsWith(href);
	}
</script>

<svelte:window onkeydown={handleGlobalKeydown} />

{#if appState.authMode === 'builtin' && !appState.authenticated}
	<AuthGate />
{:else}
<div class="flex h-dvh flex-col overflow-hidden bg-[#faf8f5] dark:bg-[#141413]">
	<DevBanner />

	<div class="flex min-h-0 flex-1 overflow-hidden">
		<!-- Desktop Collapsible Sidebar -->
		{#if appState.desktopSidebarOpen}
			<div class="hidden h-full shrink-0 md:block">
				<Sidebar />
			</div>
		{/if}

		<!-- Mobile Slide-Over Chat History Drawer -->
		{#if appState.mobileDrawerOpen}
			<div class="fixed inset-0 z-50 flex md:hidden">
				<div class="relative z-10 h-full">
					<Sidebar mobile={true} />
				</div>
				<button
					type="button"
					aria-label="Close navigation drawer"
					onclick={() => (appState.mobileDrawerOpen = false)}
					class="flex-1 bg-stone-950/40 backdrop-blur-[1px]"
				></button>
			</div>
		{/if}

		<!-- Main Column -->
		<div class="flex min-w-0 flex-1 flex-col overflow-hidden">
			<!-- Clean Top Bar -->
			<header
				class="relative z-30 flex h-13 shrink-0 items-center justify-between gap-2 border-b border-stone-200/70 bg-[#faf8f5]/90 px-3 backdrop-blur-md md:px-5 dark:border-stone-800/80 dark:bg-[#141413]/90"
			>
				<div class="flex items-center gap-2">
					<!-- Mobile hamburger -->
					<button
						type="button"
						onclick={() => (appState.mobileDrawerOpen = true)}
						aria-label="Open chat history"
						class="rounded-lg p-2 text-stone-600 hover:bg-stone-200/70 md:hidden dark:text-stone-300 dark:hover:bg-stone-800"
					>
						<Menu class="h-5 w-5" />
					</button>

					<!-- Desktop sidebar toggle -->
					<button
						type="button"
						onclick={() => (appState.desktopSidebarOpen = !appState.desktopSidebarOpen)}
						aria-label="Toggle sidebar"
						class="hidden rounded-lg p-2 text-stone-500 hover:bg-stone-200/70 hover:text-stone-800 md:inline-flex dark:text-stone-400 dark:hover:bg-stone-800 dark:hover:text-stone-100"
					>
						{#if appState.desktopSidebarOpen}
							<PanelLeftClose class="h-4 w-4" />
						{:else}
							<PanelLeftOpen class="h-4 w-4" />
						{/if}
					</button>

					<a
						href="/"
						class="flex items-center gap-2 text-sm font-semibold tracking-tight text-stone-900 md:hidden dark:text-stone-100"
					>
						<span>Krakari</span>
						{#if appState.appEnv === 'dev'}
							<span
								class="rounded-md bg-amber-500 px-1.5 py-0.5 text-[10px] font-bold text-stone-950"
							>
								DEV
							</span>
						{/if}
					</a>
				</div>

				<!-- Right Controls: Upload Activity Pill + Profile Switcher / Proxy Auth Badge + Theme Toggle -->
				<div class="flex items-center gap-2">
					<UploadActivityPill />

					{#if appState.authMode !== 'local'}
						<div
							class="inline-flex items-center gap-1.5 rounded-full border border-stone-200/90 bg-stone-100/90 py-1 pr-1.5 pl-2.5 text-xs font-medium text-stone-800 dark:border-stone-700/80 dark:bg-stone-800/80 dark:text-stone-100"
						>
							<User class="h-3.5 w-3.5 text-amber-700 dark:text-amber-400" />
							<span class="max-w-24 truncate">{appState.currentUser}</span>
							{#if appState.authMode === 'builtin'}
								<button
									type="button"
									onclick={() => appState.logoutBuiltin()}
									title="Sign out"
									aria-label="Sign out"
									class="ml-0.5 rounded-full p-1 text-stone-500 transition hover:bg-stone-200/80 hover:text-stone-900 dark:text-stone-400 dark:hover:bg-stone-700 dark:hover:text-stone-100"
								>
									<LogOut class="h-3.5 w-3.5" />
								</button>
							{:else if safeLogoutUrl}
								<a
									href={safeLogoutUrl}
									title="Sign out"
									aria-label="Sign out"
									class="ml-0.5 rounded-full p-1 text-stone-500 transition hover:bg-stone-200/80 hover:text-stone-900 dark:text-stone-400 dark:hover:bg-stone-700 dark:hover:text-stone-100"
								>
									<LogOut class="h-3.5 w-3.5" />
								</a>
							{/if}
						</div>
					{:else}
						<!-- Compact Avatar Menu on Mobile (scales cleanly to 3+ family members) -->
						<div class="relative sm:hidden">
							<button
								type="button"
								onclick={() => (profileMenuOpen = !profileMenuOpen)}
								aria-label="Switch household profile"
								aria-expanded={profileMenuOpen}
								class="inline-flex items-center gap-1 rounded-full border border-stone-200/90 bg-stone-100/90 py-1 pr-2 pl-2.5 text-xs font-medium text-stone-800 dark:border-stone-700/80 dark:bg-stone-800/80 dark:text-stone-100"
							>
								<User class="h-3.5 w-3.5 text-amber-700 dark:text-amber-400" />
								<span class="max-w-20 truncate">{appState.currentUser}</span>
								<ChevronDown class="h-3 w-3 opacity-70" />
							</button>
							{#if profileMenuOpen}
								<button
									type="button"
									aria-label="Close profile menu"
									onclick={() => (profileMenuOpen = false)}
									class="fixed inset-0 z-40 cursor-default"
								></button>
								<div
									class="absolute right-0 z-50 mt-1.5 w-44 rounded-2xl border border-stone-200 bg-white p-1.5 shadow-xl dark:border-stone-700 dark:bg-[#222220]"
								>
									{#each appState.profiles as profile (profile)}
										{@const active = appState.currentUser === profile}
										<button
											type="button"
											onclick={() => handleSwitchProfile(profile)}
											class="flex w-full items-center justify-between rounded-xl px-3 py-2 text-left text-xs font-medium transition {active
												? 'bg-amber-50 text-amber-950 dark:bg-amber-500/20 dark:text-amber-200'
												: 'text-stone-700 hover:bg-stone-100 dark:text-stone-200 dark:hover:bg-stone-800'}"
										>
											<span class="truncate">{profile}</span>
											{#if active}
												<Check class="h-3.5 w-3.5 text-amber-700 dark:text-amber-400" />
											{/if}
										</button>
									{/each}
								</div>
							{/if}
						</div>

						<!-- Desktop / Tablet Inline Profile Pills (compact menu if > 4 members) -->
						<div
							role="group"
							aria-label="Switch household profile"
							class="hidden items-center rounded-full border border-stone-200/90 bg-stone-100/90 p-0.5 sm:inline-flex dark:border-stone-700/80 dark:bg-stone-800/80"
						>
							{#each appState.profiles as profile (profile)}
								{@const active = appState.currentUser === profile}
								<button
									type="button"
									onclick={() => handleSwitchProfile(profile)}
									class="rounded-full px-3 py-1 text-xs font-medium transition {active
										? 'bg-white text-stone-950 shadow-xs dark:bg-amber-600 dark:text-stone-950'
										: 'text-stone-600 hover:text-stone-900 dark:text-stone-300 dark:hover:text-stone-100'}"
								>
									{profile}
								</button>
							{/each}
						</div>
					{/if}

					<a
						href="/settings"
						aria-label="Settings"
						title="Household & Settings"
						class="rounded-full p-2 text-stone-500 transition hover:bg-stone-200/70 hover:text-stone-800 md:hidden dark:text-stone-400 dark:hover:bg-stone-800 dark:hover:text-stone-100 {activePath.startsWith('/settings') ? 'text-amber-700 dark:text-amber-400' : ''}"
					>
						<Settings class="h-4 w-4" />
					</a>

					<button
						type="button"
						onclick={() => appState.toggleDarkMode()}
						aria-label="Toggle color theme"
						class="rounded-full p-2 text-stone-500 transition hover:bg-stone-200/70 hover:text-stone-800 dark:text-stone-400 dark:hover:bg-stone-800 dark:hover:text-stone-100"
					>
						{#if appState.darkMode}
							<Sun class="h-4 w-4" />
						{:else}
							<Moon class="h-4 w-4" />
						{/if}
					</button>
				</div>
			</header>

			<!-- Page Content -->
			<main class="relative flex min-h-0 flex-1 flex-col overflow-hidden">
				{@render children()}
			</main>

			<!-- Global Always-On Chat Omni-Bar: Full on Desktop, Compact Pill -> BottomSheet on Mobile -->
			{#if showGlobalComposer}
				<!-- Desktop Docked Omni-Bar -->
				<div
					class="hidden shrink-0 border-t border-stone-200/70 bg-gradient-to-t from-[#faf8f5] via-[#faf8f5]/95 to-[#faf8f5]/80 px-6 pt-2 pb-4 md:block dark:border-stone-800/70 dark:from-[#141413] dark:via-[#141413]/95 dark:to-[#141413]/80"
				>
					{#if globalComposerStatus}
						<div class="mx-auto mb-1.5 flex max-w-3xl items-center gap-1.5 px-2 text-xs text-amber-700 dark:text-amber-400">
							<Loader2 class="h-3.5 w-3.5 animate-spin" />
							<span>{globalComposerStatus}</span>
						</div>
					{/if}
					<OmniComposer
						busy={globalComposerBusy}
						placeholderAsk={globalPlaceholder}
						onSubmit={handleGlobalComposerSubmit}
					/>
				</div>

				<!-- Mobile Compact 1-Row Ask / Capture Pill (Recovers ~55px viewport height on phones) -->
				<div class="shrink-0 border-t border-stone-200/60 bg-[#faf8f5]/95 px-3 py-1.5 md:hidden dark:border-stone-800/70 dark:bg-[#141413]/95">
					<button
						type="button"
						onclick={() => (mobileCaptureSheetOpen = true)}
						class="flex w-full items-center justify-between gap-2 rounded-full border border-stone-200/90 bg-white px-3.5 py-2 text-left text-xs text-stone-500 shadow-2xs transition active:scale-[0.99] dark:border-stone-700/80 dark:bg-[#1e1e1c] dark:text-stone-400"
					>
						<span class="flex min-w-0 items-center gap-2">
							<Sparkles class="h-3.5 w-3.5 shrink-0 text-amber-600 dark:text-amber-400" />
							<span class="truncate">Ask Krakari or drop a photo / PDF…</span>
						</span>
						<span class="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-stone-900 text-white dark:bg-amber-600 dark:text-stone-950">
							<Plus class="h-3.5 w-3.5" />
						</span>
					</button>
				</div>
			{/if}

			<!-- Mobile 5-Tab Family Hub Bar (Today, Tasks, Lists, Vault, Kitchen) -->
			<nav
				aria-label="Primary navigation"
				class="pb-safe grid shrink-0 grid-cols-5 border-t border-stone-200/80 bg-[#faf8f5]/95 pt-1.5 backdrop-blur-md md:hidden dark:border-stone-800 dark:bg-[#161614]/95"
			>
				{#each mobileCoreTabs as tab (tab.href)}
					{@const isActive = isMobileTabActive(tab.href)}
					{@const Icon = tab.icon}
					<a
						href={tab.href}
						class="flex flex-col items-center gap-0.5 py-1 text-[11px] font-medium transition {isActive
							? 'text-amber-700 dark:text-amber-400'
							: 'text-stone-500 dark:text-stone-400'}"
					>
						<Icon class="h-5 w-5" />
						<span>{tab.label}</span>
					</a>
				{/each}
			</nav>
		</div>
	</div>

	<!-- Mobile Bottom Sheet Composer (Opened from compact Ask/Capture pill) -->
	<BottomSheet
		open={mobileCaptureSheetOpen}
		title="Ask or Capture"
		subtitle="Drop photos, PDFs, circulars, or ask a question"
		maxHeightClass="max-h-[75dvh]"
		onClose={() => (mobileCaptureSheetOpen = false)}
	>
		{#if globalComposerStatus}
			<div class="mb-2 flex items-center gap-1.5 text-xs text-amber-700 dark:text-amber-400">
				<Loader2 class="h-3.5 w-3.5 animate-spin" />
				<span>{globalComposerStatus}</span>
			</div>
		{/if}
		<OmniComposer
			busy={globalComposerBusy}
			placeholderAsk={globalPlaceholder}
			onSubmit={handleGlobalComposerSubmit}
		/>
	</BottomSheet>

	<SourceDrawer />
	<ToastHost />
	<ConfirmDialog />
</div>
{/if}
