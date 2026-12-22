<script lang="ts">
	import { Loader2, Lock, ShieldCheck, Sparkles } from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import { appState } from '$lib/stores/user.svelte';

	let username = $state('');
	let displayName = $state('');
	let password = $state('');
	let confirmPassword = $state('');
	let busy = $state(false);
	let errorMsg = $state<string | null>(null);

	async function handleSetup(e: Event) {
		e.preventDefault();
		errorMsg = null;
		if (password.length < 8) {
			errorMsg = 'Password must be at least 8 characters.';
			return;
		}
		if (password !== confirmPassword) {
			errorMsg = 'Passwords do not match.';
			return;
		}
		busy = true;
		try {
			await api.setupBuiltinAuth({
				username: username.trim().toLowerCase(),
				display_name: displayName.trim() || username.trim(),
				password
			});
			await appState.init();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Setup failed';
		} finally {
			busy = false;
		}
	}

	async function handleLogin(e: Event) {
		e.preventDefault();
		errorMsg = null;
		busy = true;
		try {
			await api.loginBuiltinAuth({
				username: username.trim(),
				password
			});
			password = '';
			await appState.init();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Sign in failed';
		} finally {
			busy = false;
		}
	}
</script>

<div class="flex min-h-dvh items-center justify-center bg-[#faf8f5] p-4 dark:bg-[#141413]">
	<div
		class="w-full max-w-md rounded-3xl border border-stone-200/90 bg-white p-6 shadow-xl dark:border-stone-800 dark:bg-[#1d1d1b]"
	>
		<div class="mb-5 flex items-center gap-3">
			<span
				class="flex h-10 w-10 items-center justify-center rounded-2xl bg-gradient-to-br from-amber-600 to-amber-800 text-amber-50 shadow-xs"
			>
				{#if appState.needsSetup}
					<ShieldCheck class="h-5 w-5" />
				{:else}
					<Sparkles class="h-5 w-5" />
				{/if}
			</span>
			<div>
				<h1 class="text-lg font-semibold tracking-tight text-stone-900 dark:text-stone-100">
					{appState.needsSetup ? `Set up ${appState.householdName}` : appState.householdName}
				</h1>
				<p class="text-xs text-stone-500 dark:text-stone-400">
					{appState.needsSetup
						? 'Create the first household administrator account to unlock your private brain.'
						: 'Sign in with your household account.'}
				</p>
			</div>
		</div>

		{#if errorMsg}
			<div
				class="mb-4 rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs text-red-800 dark:border-red-900/50 dark:bg-red-950/40 dark:text-red-300"
			>
				{errorMsg}
			</div>
		{/if}

		{#if appState.needsSetup}
			<form onsubmit={handleSetup} class="space-y-3.5">
				<div>
					<label class="mb-1 block text-xs font-medium text-stone-700 dark:text-stone-300">
						Admin Username
						<input
							type="text"
							required
							autocomplete="username"
							placeholder="e.g. alex"
							bind:value={username}
							class="mt-1 w-full rounded-xl border border-stone-300 bg-stone-50 px-3 py-2 text-sm text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
					</label>
				</div>
				<div>
					<label class="mb-1 block text-xs font-medium text-stone-700 dark:text-stone-300">
						Display Name
						<input
							type="text"
							required
							placeholder="e.g. Alex"
							bind:value={displayName}
							class="mt-1 w-full rounded-xl border border-stone-300 bg-stone-50 px-3 py-2 text-sm text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
					</label>
				</div>
				<div>
					<label class="mb-1 block text-xs font-medium text-stone-700 dark:text-stone-300">
						Password (8+ characters)
						<input
							type="password"
							required
							minlength="8"
							autocomplete="new-password"
							bind:value={password}
							class="mt-1 w-full rounded-xl border border-stone-300 bg-stone-50 px-3 py-2 text-sm text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
					</label>
				</div>
				<div>
					<label class="mb-1 block text-xs font-medium text-stone-700 dark:text-stone-300">
						Confirm Password
						<input
							type="password"
							required
							minlength="8"
							autocomplete="new-password"
							bind:value={confirmPassword}
							class="mt-1 w-full rounded-xl border border-stone-300 bg-stone-50 px-3 py-2 text-sm text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
					</label>
				</div>
				<button
					type="submit"
					disabled={busy}
					class="flex w-full items-center justify-center gap-2 rounded-xl bg-stone-900 px-4 py-2.5 text-sm font-semibold text-white transition hover:bg-stone-800 disabled:opacity-50 dark:bg-amber-600 dark:text-stone-950 dark:hover:bg-amber-500"
				>
					{#if busy}
						<Loader2 class="h-4 w-4 animate-spin" />
						<span>Creating Admin…</span>
					{:else}
						<Lock class="h-4 w-4" />
						<span>Create Admin &amp; Continue</span>
					{/if}
				</button>
			</form>
		{:else}
			<form onsubmit={handleLogin} class="space-y-3.5">
				<div>
					<label class="mb-1 block text-xs font-medium text-stone-700 dark:text-stone-300">
						Username
						<input
							type="text"
							required
							autocomplete="username"
							bind:value={username}
							class="mt-1 w-full rounded-xl border border-stone-300 bg-stone-50 px-3 py-2 text-sm text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
					</label>
				</div>
				<div>
					<label class="mb-1 block text-xs font-medium text-stone-700 dark:text-stone-300">
						Password
						<input
							type="password"
							required
							autocomplete="current-password"
							bind:value={password}
							class="mt-1 w-full rounded-xl border border-stone-300 bg-stone-50 px-3 py-2 text-sm text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
					</label>
				</div>
				<button
					type="submit"
					disabled={busy}
					class="flex w-full items-center justify-center gap-2 rounded-xl bg-stone-900 px-4 py-2.5 text-sm font-semibold text-white transition hover:bg-stone-800 disabled:opacity-50 dark:bg-amber-600 dark:text-stone-950 dark:hover:bg-amber-500"
				>
					{#if busy}
						<Loader2 class="h-4 w-4 animate-spin" />
						<span>Signing in…</span>
					{:else}
						<Lock class="h-4 w-4" />
						<span>Sign In</span>
					{/if}
				</button>
			</form>
		{/if}
	</div>
</div>
