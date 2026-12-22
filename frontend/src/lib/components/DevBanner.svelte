<script lang="ts">
	import { AlertTriangle } from 'lucide-svelte';
	import { appState } from '$lib/stores/user.svelte';
</script>

{#if appState.appEnv === 'dev'}
	<div
		role="status"
		class="sticky top-0 z-50 flex items-center justify-center gap-2 bg-amber-500 px-3 py-1.5 text-center text-xs font-semibold tracking-wide text-stone-950 shadow-xs"
	>
		<AlertTriangle class="h-3.5 w-3.5 shrink-0" />
		<span>DEV ENVIRONMENT — Sandbox data only</span>
	</div>
{/if}
