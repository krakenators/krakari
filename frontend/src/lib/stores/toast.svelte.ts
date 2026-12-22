export interface ToastAction {
	label: string;
	href: string;
}

export interface ToastItem {
	id: string;
	message: string;
	kind: 'success' | 'error' | 'info';
	action?: ToastAction;
}

class ToastStore {
	items = $state<ToastItem[]>([]);

	show(
		message: string,
		kind: ToastItem['kind'] = 'info',
		opts?: { durationMs?: number; action?: ToastAction }
	): string {
		const id = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
		const item: ToastItem = { id, message, kind, action: opts?.action };
		this.items = [...this.items.slice(-3), item];
		const duration = opts?.durationMs ?? (kind === 'error' ? 5000 : 3200);
		if (duration > 0 && typeof window !== 'undefined') {
			window.setTimeout(() => this.dismiss(id), duration);
		}
		return id;
	}

	success(message: string, opts?: { durationMs?: number; action?: ToastAction }): string {
		return this.show(message, 'success', opts);
	}

	error(message: string, opts?: { durationMs?: number; action?: ToastAction }): string {
		return this.show(message, 'error', opts);
	}

	info(message: string, opts?: { durationMs?: number; action?: ToastAction }): string {
		return this.show(message, 'info', opts);
	}

	dismiss(id: string): void {
		this.items = this.items.filter((t) => t.id !== id);
	}
}

export const toastStore = new ToastStore();
