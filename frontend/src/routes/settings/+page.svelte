<script lang="ts">
	import { Settings, Shield } from 'lucide-svelte';
	import ConnectorsSettingsCard from '$lib/components/ConnectorsSettingsCard.svelte';
	import NotificationSettingsCard from '$lib/components/NotificationSettingsCard.svelte';
	import { appState } from '$lib/stores/user.svelte';
</script>

<div class="h-full overflow-y-auto px-4 pt-5 pb-28 sm:px-8 sm:pt-7">
	<div class="mx-auto max-w-4xl space-y-5">
		<div class="flex flex-wrap items-center justify-between gap-3">
			<div>
				<div class="flex items-center gap-2">
					<Settings class="h-5 w-5 text-amber-600 dark:text-amber-400" />
					<h1 class="text-2xl font-semibold tracking-tight text-stone-900 dark:text-stone-50">
						User Settings
					</h1>
				</div>
				<p class="mt-0.5 text-sm text-stone-500 dark:text-stone-400">
					Manage your personal connected accounts, notification preferences, and active identity.
				</p>
			</div>

			{#if appState.isAdmin}
				<a
					href="/admin"
					class="inline-flex items-center gap-1.5 rounded-xl border border-amber-300/80 bg-amber-50 px-3 py-1.5 text-xs font-semibold text-amber-900 transition hover:bg-amber-100 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-300"
				>
					<Shield class="h-3.5 w-3.5" />
					<span>Admin Portal</span>
				</a>
			{/if}
		</div>

		<!-- Active User Identity -->
		<div class="rounded-2xl border border-stone-200/80 bg-white p-4 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]">
			<p class="text-xs font-semibold tracking-wider text-stone-500 uppercase dark:text-stone-400">
				Your Active Identity
			</p>
			<div class="mt-2 flex flex-wrap items-center gap-2">
				<span class="text-sm font-semibold text-stone-900 dark:text-stone-100">{appState.currentUser}</span>
				{#each appState.currentUserCircles as c (c)}
					<span class="rounded-full bg-amber-100/80 px-2.5 py-0.5 text-xs font-medium capitalize text-amber-900 dark:bg-amber-500/20 dark:text-amber-300">
						{c}
					</span>
				{/each}
			</div>
		</div>

		<!-- Personal 1-Click OAuth2 Connectors (3-State Wizard) -->
		<ConnectorsSettingsCard />

		<!-- Per-User Daily Digest, Task Reminders & Push Notification Settings -->
		<NotificationSettingsCard />
	</div>
</div>
