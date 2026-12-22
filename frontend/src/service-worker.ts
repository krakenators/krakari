/// <reference types="@sveltejs/kit" />
/// <reference no-default-lib="true"/>
/// <reference lib="esnext" />
/// <reference lib="webworker" />

import { build, files, version } from '$service-worker';

const sw = self as unknown as ServiceWorkerGlobalScope;
const CACHE_NAME = `family-brain-static-${version}`;
const STATIC_ASSETS = new Set([...build, ...files]);

sw.addEventListener('install', (event) => {
	event.waitUntil(
		caches
			.open(CACHE_NAME)
			.then((cache) => cache.addAll([...STATIC_ASSETS]))
			.then(() => sw.skipWaiting())
	);
});

sw.addEventListener('activate', (event) => {
	event.waitUntil(
		caches
			.keys()
			.then((keys) =>
				Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
			)
			.then(() => sw.clients.claim())
	);
});

sw.addEventListener('fetch', (event) => {
	const { request } = event;
	if (request.method !== 'GET') return;

	const url = new URL(request.url);
	if (url.origin !== sw.location.origin) return;

	// SECURITY: Never cache authenticated API endpoints or proxied document files in Cache Storage.
	if (
		url.pathname.startsWith('/api/') ||
		url.pathname.startsWith('/documents/') ||
		url.pathname.startsWith('/ingest/')
	) {
		return;
	}

	// Cache-first for versioned SvelteKit static build assets & icons
	if (STATIC_ASSETS.has(url.pathname)) {
		event.respondWith(
			caches.match(request).then((cached) => cached || fetch(request))
		);
		return;
	}

	// Network-first with cached SPA shell fallback for app navigations (enables PWA & /share target)
	if (request.mode === 'navigate') {
		event.respondWith(
			fetch(request).catch(async () => {
				const fallback = await caches.match('/index.html');
				return fallback || new Response('Offline — reconnect to reach Family Brain.', { status: 503 });
			})
		);
	}
});

// Native PWA Web Push notifications (VAPID)
sw.addEventListener('push', (event) => {
	let data: { title?: string; body?: string; url?: string; tag?: string } = {};
	try {
		data = event.data ? event.data.json() : {};
	} catch {
		data = { body: event.data ? event.data.text() : '' };
	}
	const title = data.title || 'Family Brain';
	const options: NotificationOptions = {
		body: data.body || 'You have a new household update.',
		icon: '/icons/icon-192.png',
		badge: '/icons/icon-192.png',
		tag: data.tag || 'family-brain',
		data: { url: data.url || '/' }
	};
	event.waitUntil(sw.registration.showNotification(title, options));
});

sw.addEventListener('notificationclick', (event) => {
	event.notification.close();
	const targetUrl = (event.notification.data && event.notification.data.url) || '/';
	event.waitUntil(
		sw.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clients) => {
			for (const client of clients) {
				if ('focus' in client && client.url.startsWith(sw.location.origin)) {
					client.navigate(targetUrl);
					return client.focus();
				}
			}
			return sw.clients.openWindow(targetUrl);
		})
	);
});
