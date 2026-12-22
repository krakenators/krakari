<script lang="ts">
	import { Bell, Check, Loader2, Mail, Send, Smartphone, Sparkles } from 'lucide-svelte';
	import { onMount } from 'svelte';
	import { api } from '$lib/api/client';

	const DAYS = [
		{ id: 'mon', label: 'M' },
		{ id: 'tue', label: 'T' },
		{ id: 'wed', label: 'W' },
		{ id: 'thu', label: 'T' },
		{ id: 'fri', label: 'F' },
		{ id: 'sat', label: 'S' },
		{ id: 'sun', label: 'S' }
	];

	let loading = $state(true);
	let saving = $state(false);
	let testing = $state(false);
	let sendingDigest = $state(false);
	let subscribingPush = $state(false);
	let statusMsg = $state<string | null>(null);
	let errorMsg = $state<string | null>(null);

	let prefs = $state<Record<string, any> | null>(null);

	function urlBase64ToUint8Array(base64String: string): Uint8Array {
		const padding = '='.repeat((4 - (base64String.length % 4)) % 4);
		const base64 = (base64String + padding).replace(/-/g, '+').replace(/_/g, '/');
		const rawData = window.atob(base64);
		const outputArray = new Uint8Array(rawData.length);
		for (let i = 0; i < rawData.length; ++i) {
			outputArray[i] = rawData.charCodeAt(i);
		}
		return outputArray;
	}

	async function loadPrefs() {
		loading = true;
		errorMsg = null;
		try {
			prefs = await api.getNotificationPreferences();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to load notification preferences.';
		} finally {
			loading = false;
		}
	}

	async function savePrefs() {
		if (!prefs) return;
		saving = true;
		statusMsg = null;
		errorMsg = null;
		try {
			prefs = await api.updateNotificationPreferences({
				digest_enabled: prefs.digest_enabled,
				digest_time: prefs.digest_time,
				timezone: prefs.timezone,
				digest_days: prefs.digest_days,
				reminders_enabled: prefs.reminders_enabled,
				email_enabled: prefs.email_enabled,
				email_address: prefs.email_address,
				ntfy_enabled: prefs.ntfy_enabled,
				ntfy_topic: prefs.ntfy_topic,
				webpush_enabled: prefs.webpush_enabled,
				include_calendar: prefs.include_calendar,
				include_tasks: prefs.include_tasks,
				include_pantry: prefs.include_pantry,
				include_upcoming: prefs.include_upcoming
			});
			statusMsg = 'Notification preferences saved.';
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to save preferences.';
		} finally {
			saving = false;
		}
	}

	function toggleDay(dayId: string) {
		if (!prefs) return;
		const cur: string[] = Array.isArray(prefs.digest_days) ? [...prefs.digest_days] : [];
		if (cur.includes(dayId)) {
			if (cur.length <= 1) return;
			prefs.digest_days = cur.filter((d) => d !== dayId);
		} else {
			prefs.digest_days = [...cur, dayId];
		}
	}

	async function enableDeviceWebPush() {
		if (!prefs?.channels?.vapid_public_key) {
			errorMsg = 'Server VAPID keys are not configured yet.';
			return;
		}
		if (typeof window === 'undefined' || !('serviceWorker' in navigator) || !('PushManager' in window)) {
			errorMsg = 'Web Push is not supported in this browser (on iOS, install Family Brain to Home Screen first).';
			return;
		}
		subscribingPush = true;
		errorMsg = null;
		statusMsg = null;
		try {
			const permission = await Notification.requestPermission();
			if (permission !== 'granted') {
				errorMsg = 'Notification permission was not granted.';
				return;
			}
			const reg = await navigator.serviceWorker.ready;
			const sub = await reg.pushManager.subscribe({
				userVisibleOnly: true,
				applicationServerKey: urlBase64ToUint8Array(prefs.channels.vapid_public_key) as BufferSource
			});
			const jsonSub = sub.toJSON();
			if (!jsonSub.endpoint || !jsonSub.keys?.p256dh || !jsonSub.keys?.auth) {
				throw new Error('Browser returned an incomplete push subscription.');
			}
			await api.subscribeWebPush({
				endpoint: jsonSub.endpoint,
				keys: { p256dh: jsonSub.keys.p256dh, auth: jsonSub.keys.auth }
			});
			prefs.webpush_enabled = true;
			await savePrefs();
			statusMsg = 'This device is now subscribed to Family Brain PWA push notifications!';
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to enable browser push.';
		} finally {
			subscribingPush = false;
		}
	}

	async function handleSendTest() {
		testing = true;
		statusMsg = null;
		errorMsg = null;
		try {
			const res = await api.sendTestNotification();
			const summary = Object.entries(res.results)
				.map(([ch, st]) => `${ch}: ${st}`)
				.join(' · ');
			statusMsg = `Test sent (${summary})`;
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Test notification failed.';
		} finally {
			testing = false;
		}
	}

	async function handleSendDigestNow() {
		sendingDigest = true;
		statusMsg = null;
		errorMsg = null;
		try {
			const res = await api.sendDigestNow();
			const summary = Object.entries(res.results)
				.map(([ch, st]) => `${ch}: ${st}`)
				.join(' · ');
			statusMsg = `Digest sent (${summary})`;
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to send digest.';
		} finally {
			sendingDigest = false;
		}
	}

	onMount(() => {
		loadPrefs();
	});
</script>

<section
	class="rounded-3xl border border-stone-200/80 bg-white/90 p-5 shadow-xs dark:border-stone-800 dark:bg-stone-900/70"
>
	<div class="mb-4 flex flex-wrap items-center justify-between gap-2">
		<div class="flex items-center gap-2.5">
			<span class="flex h-9 w-9 items-center justify-center rounded-2xl bg-amber-100/80 text-amber-800 dark:bg-amber-500/20 dark:text-amber-300">
				<Bell class="h-4.5 w-4.5" />
			</span>
			<div>
				<h2 class="text-base font-semibold text-stone-900 dark:text-stone-100">
					My Notifications &amp; Daily Digest
				</h2>
				<p class="text-xs text-stone-500 dark:text-stone-400">
					Configure your personal morning briefing, task reminders, and delivery channels.
				</p>
			</div>
		</div>
	</div>

	{#if loading}
		<div class="flex items-center gap-2 py-4 text-xs text-stone-500">
			<Loader2 class="h-4 w-4 animate-spin" />
			<span>Loading notification settings…</span>
		</div>
	{:else if prefs}
		<div class="space-y-4">
			<!-- Cadence & Schedule -->
			<div class="grid gap-3 rounded-2xl border border-stone-200/70 bg-stone-50/70 p-3.5 sm:grid-cols-2 dark:border-stone-800 dark:bg-stone-950/40">
				<label class="flex items-center justify-between gap-3 text-sm font-medium text-stone-800 dark:text-stone-200">
					<span>Morning Daily Digest</span>
					<input type="checkbox" bind:checked={prefs.digest_enabled} class="h-4 w-4 accent-emerald-600" />
				</label>
				<label class="flex items-center justify-between gap-3 text-sm font-medium text-stone-800 dark:text-stone-200">
					<span>Real-Time Task Reminders</span>
					<input type="checkbox" bind:checked={prefs.reminders_enabled} class="h-4 w-4 accent-emerald-600" />
				</label>

				{#if prefs.digest_enabled}
					<div class="space-y-1">
						<span class="text-[11px] font-medium text-stone-500">Delivery Time</span>
						<input
							type="time"
							bind:value={prefs.digest_time}
							class="w-full rounded-xl border border-stone-200 bg-white px-3 py-1.5 text-sm dark:border-stone-700 dark:bg-stone-900"
						/>
					</div>
					<div class="space-y-1">
						<span class="text-[11px] font-medium text-stone-500">Timezone</span>
						<input
							type="text"
							bind:value={prefs.timezone}
							placeholder="America/New_York"
							class="w-full rounded-xl border border-stone-200 bg-white px-3 py-1.5 text-sm dark:border-stone-700 dark:bg-stone-900"
						/>
					</div>
					<div class="sm:col-span-2">
						<span class="mb-1.5 block text-[11px] font-medium text-stone-500">Days</span>
						<div class="flex flex-wrap gap-1.5">
							{#each DAYS as d (d.id)}
								{@const active = (prefs.digest_days || []).includes(d.id)}
								<button
									type="button"
									onclick={() => toggleDay(d.id)}
									class="h-8 w-8 rounded-full text-xs font-semibold transition {active
										? 'bg-emerald-700 text-white dark:bg-emerald-500 dark:text-stone-950'
										: 'border border-stone-200 bg-white text-stone-500 dark:border-stone-700 dark:bg-stone-900'}"
								>
									{d.label}
								</button>
							{/each}
						</div>
					</div>
					<div class="flex flex-wrap gap-3 pt-1 text-xs text-stone-700 sm:col-span-2 dark:text-stone-300">
						<label class="inline-flex items-center gap-1.5"><input type="checkbox" bind:checked={prefs.include_calendar} class="accent-emerald-600" /> Calendar</label>
						<label class="inline-flex items-center gap-1.5"><input type="checkbox" bind:checked={prefs.include_tasks} class="accent-emerald-600" /> Tasks</label>
						<label class="inline-flex items-center gap-1.5"><input type="checkbox" bind:checked={prefs.include_pantry} class="accent-emerald-600" /> Expiring Pantry</label>
						<label class="inline-flex items-center gap-1.5"><input type="checkbox" bind:checked={prefs.include_upcoming} class="accent-emerald-600" /> Upcoming Records</label>
					</div>
				{/if}
			</div>

			<!-- Delivery Channels -->
			<div class="grid gap-3 sm:grid-cols-3">
				<!-- ntfy -->
				<div class="flex flex-col gap-2 rounded-2xl border border-stone-200/80 p-3.5 dark:border-stone-800">
					<div class="flex items-center justify-between">
						<span class="inline-flex items-center gap-1.5 text-xs font-semibold text-stone-800 dark:text-stone-200">
							<Smartphone class="h-3.5 w-3.5 text-emerald-600" /> ntfy Push
						</span>
						<input type="checkbox" bind:checked={prefs.ntfy_enabled} class="h-4 w-4 accent-emerald-600" />
					</div>
					<input
						type="text"
						bind:value={prefs.ntfy_topic}
						placeholder="family-alex"
						class="w-full rounded-xl border border-stone-200 bg-white px-2.5 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-950"
					/>
					<p class="text-[11px] text-stone-500">
						{#if prefs.channels?.ntfy_configured}
							Connected to <code class="text-[10px]">{prefs.channels.ntfy_public_url || 'ntfy'}</code>
						{:else}
							Set <code>NTFY_BASE_URL</code> on server to activate.
						{/if}
					</p>
				</div>

				<!-- Email -->
				<div class="flex flex-col gap-2 rounded-2xl border border-stone-200/80 p-3.5 dark:border-stone-800">
					<div class="flex items-center justify-between">
						<span class="inline-flex items-center gap-1.5 text-xs font-semibold text-stone-800 dark:text-stone-200">
							<Mail class="h-3.5 w-3.5 text-amber-600" /> HTML Email
						</span>
						<input type="checkbox" bind:checked={prefs.email_enabled} class="h-4 w-4 accent-emerald-600" />
					</div>
					<input
						type="email"
						bind:value={prefs.email_address}
						placeholder="you@example.com"
						class="w-full rounded-xl border border-stone-200 bg-white px-2.5 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-950"
					/>
					<p class="text-[11px] text-stone-500">
						{#if prefs.channels?.email_configured}
							SMTP ready (includes one-tap action pills).
						{:else}
							Configure <code>SMTP_HOST</code> in OpenBao to activate.
						{/if}
					</p>
				</div>

				<!-- Native PWA Web Push -->
				<div class="flex flex-col gap-2 rounded-2xl border border-stone-200/80 p-3.5 dark:border-stone-800">
					<div class="flex items-center justify-between">
						<span class="inline-flex items-center gap-1.5 text-xs font-semibold text-stone-800 dark:text-stone-200">
							<Bell class="h-3.5 w-3.5 text-sky-600" /> PWA Push
						</span>
						<input type="checkbox" bind:checked={prefs.webpush_enabled} class="h-4 w-4 accent-emerald-600" />
					</div>
					<button
						type="button"
						disabled={subscribingPush || !prefs.channels?.webpush_configured}
						onclick={enableDeviceWebPush}
						class="inline-flex items-center justify-center gap-1.5 rounded-xl border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs font-medium text-stone-800 hover:bg-stone-100 disabled:opacity-50 dark:border-stone-700 dark:bg-stone-950 dark:text-stone-200"
					>
						{#if subscribingPush}
							<Loader2 class="h-3.5 w-3.5 animate-spin" />
						{/if}
						<span>Subscribe This Device</span>
					</button>
					<p class="text-[11px] text-stone-500">
						{#if prefs.channels?.webpush_configured}
							{prefs.push_subscription_count || 0} device(s) subscribed.
						{:else}
							Add <code>VAPID_PUBLIC_KEY</code> / <code>VAPID_PRIVATE_KEY</code> to activate.
						{/if}
					</p>
				</div>
			</div>

			{#if statusMsg}
				<p class="rounded-xl bg-emerald-50 px-3 py-2 text-xs font-medium text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-300">
					{statusMsg}
				</p>
			{/if}
			{#if errorMsg}
				<p class="rounded-xl bg-red-50 px-3 py-2 text-xs font-medium text-red-700 dark:bg-red-500/15 dark:text-red-300">
					{errorMsg}
				</p>
			{/if}

			<div class="flex flex-wrap items-center gap-2 pt-1">
				<button
					type="button"
					disabled={saving}
					onclick={savePrefs}
					class="inline-flex items-center gap-1.5 rounded-full bg-stone-900 px-4 py-2 text-xs font-semibold text-white hover:bg-stone-800 disabled:opacity-50 dark:bg-amber-600 dark:text-stone-950"
				>
					{#if saving}<Loader2 class="h-3.5 w-3.5 animate-spin" />{:else}<Check class="h-3.5 w-3.5" />{/if}
					<span>Save Preferences</span>
				</button>
				<button
					type="button"
					disabled={testing}
					onclick={handleSendTest}
					class="inline-flex items-center gap-1.5 rounded-full border border-stone-200 bg-white px-3.5 py-2 text-xs font-medium text-stone-700 hover:bg-stone-100 disabled:opacity-50 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
				>
					{#if testing}<Loader2 class="h-3.5 w-3.5 animate-spin" />{:else}<Send class="h-3.5 w-3.5" />{/if}
					<span>Send Test</span>
				</button>
				<button
					type="button"
					disabled={sendingDigest}
					onclick={handleSendDigestNow}
					class="inline-flex items-center gap-1.5 rounded-full border border-emerald-200 bg-emerald-50 px-3.5 py-2 text-xs font-medium text-emerald-800 hover:bg-emerald-100 disabled:opacity-50 dark:border-emerald-500/30 dark:bg-emerald-500/15 dark:text-emerald-300"
				>
					{#if sendingDigest}<Loader2 class="h-3.5 w-3.5 animate-spin" />{:else}<Sparkles class="h-3.5 w-3.5" />{/if}
					<span>Send My Digest Now</span>
				</button>
			</div>
		</div>
	{/if}
</section>
