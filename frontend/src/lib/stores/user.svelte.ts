import { api, setActiveUserResolver, setAuthModeResolver } from '$lib/api/client';
import type { AppConfig, ChatThread, EntityItem, QueueActivityItem, UiAuthMode } from '$lib/api/types';
import { computeActivityPollDelayMs } from '$lib/utils/vaultLens';

const USER_STORAGE_KEY = 'fb_active_user';
const THEME_STORAGE_KEY = 'fb_theme';

class AppState {
	currentUser = $state<string>('');
	householdName = $state<string>('Krakari');
	currentUserCircles = $state<string[]>(['household']);
	isAdmin = $state<boolean>(false);
	availableCircles = $state<string[]>(['household', 'parents', 'private']);
	profiles = $state<string[]>([]);
	authMode = $state<UiAuthMode>('local');
	authenticated = $state<boolean>(true);
	needsSetup = $state<boolean>(false);
	logoutUrl = $state<string | null>(null);
	appEnv = $state<string>('prod');
	config = $state<AppConfig | null>(null);
	configLoaded = $state<boolean>(false);

	threads = $state<ChatThread[]>([]);
	threadsLoading = $state<boolean>(false);
	includeShared = $state<boolean>(false);

	entities = $state<EntityItem[]>([]);
	entitiesLoaded = $state<boolean>(false);

	darkMode = $state<boolean>(false);
	mobileDrawerOpen = $state<boolean>(false);
	desktopSidebarOpen = $state<boolean>(true);
	activeSourceDocId = $state<string | null>(null);
	recordsVersion = $state<number>(0);

	activeUploads = $state<QueueActivityItem[]>([]);
	recentUploads = $state<QueueActivityItem[]>([]);
	private activityTimer: ReturnType<typeof setTimeout> | null = null;
	private pollingStarted = false;
	private consecutiveIdlePolls = 0;
	private lastActivityPollAt = 0;

	constructor() {
		if (typeof window !== 'undefined') {
			const storedUser = localStorage.getItem(USER_STORAGE_KEY);
			if (storedUser && storedUser.trim()) {
				this.currentUser = storedUser.trim();
			}
			this.darkMode = document.documentElement.classList.contains('dark');
		}
		setActiveUserResolver(() => this.currentUser);
		setAuthModeResolver(() => this.authMode);
	}

	async init(): Promise<void> {
		if (typeof window !== 'undefined') {
			const storedUser = localStorage.getItem(USER_STORAGE_KEY);
			if (storedUser && storedUser.trim()) {
				this.currentUser = storedUser.trim();
			}
			this.darkMode = document.documentElement.classList.contains('dark');
		}

		try {
			const status = await api.getAuthStatus();
			this.authMode = status.auth_mode;
			this.householdName = status.household_name || 'Krakari';
			this.needsSetup = status.needs_setup;
			this.authenticated = status.authenticated;
			if (this.authMode === 'builtin' && !this.authenticated) {
				this.configLoaded = true;
				return;
			}
		} catch {
			// Fall through to /api/config for backward compatibility
		}

		try {
			const cfg = await api.getConfig();
			this.config = cfg;
			this.appEnv = cfg.app_env;
			this.householdName = cfg.household_name || this.householdName;
			this.authMode =
				cfg.auth_mode === 'proxy' || cfg.auth_mode === 'builtin' || cfg.auth_mode === 'cloudflare'
					? cfg.auth_mode
					: 'local';
			this.authenticated = true;
			this.needsSetup = false;
			this.logoutUrl = cfg.logout_url || null;
			this.currentUserCircles = cfg.current_user_circles || ['household'];
			this.isAdmin = Boolean(cfg.is_admin);
			if (cfg.available_circles && cfg.available_circles.length > 0) {
				this.availableCircles = cfg.available_circles;
			}
			if (cfg.profiles.length > 0) {
				this.profiles = cfg.profiles;
			}
			if (this.authMode !== 'local') {
				this.currentUser = cfg.current_user;
			} else if (cfg.profiles.length > 0 && !cfg.profiles.includes(this.currentUser)) {
				this.currentUser = cfg.current_user || cfg.profiles[0];
			} else if (!this.currentUser) {
				this.currentUser = cfg.current_user || cfg.profiles[0] || '';
			}
		} catch (err) {
			console.error('Failed to load /api/config', err);
		} finally {
			this.configLoaded = true;
		}

		await Promise.all([
			this.refreshThreads(),
			this.refreshEntities(),
			this.refreshUploadActivity()
		]);
		this.startActivityPolling();
	}

	async logoutBuiltin(): Promise<void> {
		if (this.authMode !== 'builtin') return;
		try {
			await api.logoutBuiltinAuth();
		} catch {
			// ignore
		}
		this.authenticated = false;
		this.currentUser = '';
		this.threads = [];
		this.entities = [];
		this.activeSourceDocId = null;
		this.activeUploads = [];
		this.recentUploads = [];
		this.consecutiveIdlePolls = 0;
		if (this.activityTimer) {
			clearTimeout(this.activityTimer);
			this.activityTimer = null;
		}
	}

	async switchUser(profile: string): Promise<void> {
		if (this.authMode !== 'local') return;
		if (profile === this.currentUser) return;
		this.currentUser = profile;
		// Immediately clear user-scoped activity & open source drawer so private docs never linger across switches
		this.activeSourceDocId = null;
		this.activeUploads = [];
		this.recentUploads = [];
		if (typeof window !== 'undefined') {
			localStorage.setItem(USER_STORAGE_KEY, profile);
		}
		try {
			const cfg = await api.getConfig();
			this.currentUserCircles = cfg.current_user_circles || ['household'];
			this.isAdmin = Boolean(cfg.is_admin);
			if (cfg.available_circles && cfg.available_circles.length > 0) {
				this.availableCircles = cfg.available_circles;
			}
		} catch {
			// ignore
		}
		await Promise.all([this.refreshThreads(), this.refreshUploadActivity()]);
	}

	async toggleIncludeShared(): Promise<void> {
		this.includeShared = !this.includeShared;
		await this.refreshThreads();
	}

	async refreshThreads(): Promise<void> {
		this.threadsLoading = true;
		try {
			this.threads = await api.listThreads(this.includeShared);
		} catch (err) {
			console.error('Failed to load threads', err);
		} finally {
			this.threadsLoading = false;
		}
	}

	upsertThreadInList(thread: ChatThread): void {
		const filtered = this.threads.filter((t) => t.id !== thread.id);
		this.threads = [thread, ...filtered];
	}

	removeThreadFromList(threadId: string): void {
		this.threads = this.threads.filter((t) => t.id !== threadId);
	}

	async refreshEntities(): Promise<void> {
		try {
			this.entities = await api.listEntities();
			this.entitiesLoaded = true;
		} catch (err) {
			console.error('Failed to load entities', err);
		}
	}

	toggleDarkMode(): void {
		this.darkMode = !this.darkMode;
		if (typeof window !== 'undefined') {
			document.documentElement.classList.toggle('dark', this.darkMode);
			localStorage.setItem(THEME_STORAGE_KEY, this.darkMode ? 'dark' : 'light');
		}
	}

	openSourceDrawer(documentId: string): void {
		this.activeSourceDocId = documentId;
	}

	closeSourceDrawer(): void {
		this.activeSourceDocId = null;
	}

	notifyRecordsChanged(): void {
		this.recordsVersion += 1;
		this.consecutiveIdlePolls = 0;
		void this.refreshUploadActivity().finally(() => {
			if (this.pollingStarted) this.scheduleNextActivityPoll();
		});
	}

	async refreshUploadActivity(): Promise<void> {
		if (this.authMode === 'builtin' && !this.authenticated) return;
		const requestedUser = this.currentUser;
		this.lastActivityPollAt = Date.now();
		try {
			const prevActiveIds = new Set(this.activeUploads.map((item) => item.id));
			const res = await api.getQueueActivity(6);
			// Discard stale response if user switched mid-flight
			if (this.currentUser !== requestedUser) return;
			this.activeUploads = res.active || [];
			this.recentUploads = res.recent || [];
			if (this.activeUploads.length > 0) {
				this.consecutiveIdlePolls = 0;
			} else {
				this.consecutiveIdlePolls += 1;
			}

			const currActiveIds = new Set(this.activeUploads.map((item) => item.id));
			let anyFinished = false;
			for (const id of prevActiveIds) {
				if (!currActiveIds.has(id)) {
					anyFinished = true;
					break;
				}
			}
			if (anyFinished) {
				this.recordsVersion += 1;
				void this.refreshEntities();
			}
		} catch {
			// Ignore transient poll errors
		}
	}

	private scheduleNextActivityPoll(): void {
		if (this.activityTimer) {
			clearTimeout(this.activityTimer);
			this.activityTimer = null;
		}
		if (typeof document !== 'undefined' && document.hidden) return;
		if (this.authMode === 'builtin' && !this.authenticated) return;

		const delay = computeActivityPollDelayMs({
			activeCount: this.activeUploads.length,
			consecutiveIdlePolls: this.consecutiveIdlePolls
		});
		this.activityTimer = setTimeout(async () => {
			this.activityTimer = null;
			if (typeof document !== 'undefined' && document.hidden) return;
			await this.refreshUploadActivity();
			this.scheduleNextActivityPoll();
		}, delay);
	}

	private startActivityPolling(): void {
		if (this.pollingStarted || typeof window === 'undefined') return;
		this.pollingStarted = true;

		const refreshIfStale = () => {
			if (typeof document !== 'undefined' && document.hidden) return;
			if (this.authMode === 'builtin' && !this.authenticated) return;
			const elapsed = Date.now() - this.lastActivityPollAt;
			if (elapsed >= 5000) {
				void this.refreshUploadActivity().finally(() => {
					this.scheduleNextActivityPoll();
				});
			} else {
				this.scheduleNextActivityPoll();
			}
		};

		document.addEventListener('visibilitychange', () => {
			if (document.hidden) {
				if (this.activityTimer) {
					clearTimeout(this.activityTimer);
					this.activityTimer = null;
				}
			} else {
				refreshIfStale();
			}
		});

		window.addEventListener('focus', () => {
			refreshIfStale();
		});

		this.scheduleNextActivityPoll();
	}
}

export const appState = new AppState();
