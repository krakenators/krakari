<script lang="ts">
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { Loader2 } from 'lucide-svelte';
	import { buildVaultRedirectUrl } from '$lib/utils/vaultLens';

	const targetUrl = $derived(buildVaultRedirectUrl('library', page.url.searchParams));

	onMount(() => {
		void goto(targetUrl, { replaceState: true });
	});
</script>

<div class="flex flex-1 items-center justify-center p-8 text-sm text-stone-500 dark:text-stone-400">
	<div class="flex items-center gap-2">
		<Loader2 class="h-4 w-4 animate-spin text-amber-600" />
		<span>
			Opening Documents in <a href={targetUrl} class="font-medium text-amber-700 underline dark:text-amber-400">Vault</a>…
		</span>
	</div>
</div>
