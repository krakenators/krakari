export interface ConfirmOptions {
	title: string;
	message: string;
	confirmLabel?: string;
	cancelLabel?: string;
	destructive?: boolean;
}

class ConfirmDialogStore {
	open = $state<boolean>(false);
	options = $state<ConfirmOptions | null>(null);
	private resolver: ((value: boolean) => void) | null = null;

	ask(options: ConfirmOptions): Promise<boolean> {
		if (this.resolver) {
			this.resolver(false);
			this.resolver = null;
		}
		this.options = options;
		this.open = true;
		return new Promise<boolean>((resolve) => {
			this.resolver = resolve;
		});
	}

	resolve(confirmed: boolean): void {
		this.open = false;
		const fn = this.resolver;
		this.resolver = null;
		this.options = null;
		fn?.(confirmed);
	}
}

export const confirmDialog = new ConfirmDialogStore();
