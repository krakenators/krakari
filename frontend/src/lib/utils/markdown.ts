import DOMPurify from 'dompurify';
import { marked } from 'marked';

marked.setOptions({
	gfm: true,
	breaks: true
});

let domPurifyHookRegistered = false;

function ensureDomPurifyHooks(): void {
	if (domPurifyHookRegistered || typeof window === 'undefined') return;
	domPurifyHookRegistered = true;
	DOMPurify.addHook('afterSanitizeAttributes', (node) => {
		if (node.tagName === 'A' && node.hasAttribute('href')) {
			const href = (node.getAttribute('href') || '').trim();
			if (href.startsWith('/') && !href.startsWith('//')) {
				node.removeAttribute('target');
				node.removeAttribute('rel');
			} else {
				node.setAttribute('target', '_blank');
				node.setAttribute('rel', 'noopener noreferrer');
			}
		}
	});
}

export function safeHttpUrl(raw: string | null | undefined): string | null {
	if (!raw || typeof raw !== 'string') return null;
	const trimmed = raw.trim();
	if (!trimmed) return null;
	try {
		const parsed = new URL(trimmed);
		if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
			return parsed.href;
		}
	} catch {
		// Invalid or relative non-HTTP URL
	}
	return null;
}

export function localTodayIso(): string {
	const now = new Date();
	const y = now.getFullYear();
	const m = String(now.getMonth() + 1).padStart(2, '0');
	const d = String(now.getDate()).padStart(2, '0');
	return `${y}-${m}-${d}`;
}

function normalizeInlineMath(raw: string): string {
	if (!raw || !raw.includes('$')) return raw;
	return raw
		.replace(
			/\$(\d*)\s*\\(?:t|d)?frac\{([^{}]+)\}\{([^{}]+)\}\$/g,
			(_, whole: string, num: string, den: string) =>
				whole ? `${whole} ${num.trim()}/${den.trim()}` : `${num.trim()}/${den.trim()}`
		)
		.replace(
			/\$(\d+)\s*\^\s*\{?\\circ\}?(?:\s*\\text\{([CF])\})?([CF])?\$/g,
			(_, deg: string, u1: string, u2: string) => `${deg}°${u1 || u2 || ''}`
		)
		.replace(/\$\s*\\times\s*\$/g, '×');
}

export function renderMarkdown(raw: string): string {
	ensureDomPurifyHooks();
	const html = marked.parse(normalizeInlineMath(raw || ''), { async: false }) as string;
	return DOMPurify.sanitize(html, {
		FORBID_TAGS: ['img', 'form', 'input', 'button', 'iframe', 'object', 'embed', 'style'],
		FORBID_ATTR: ['style'],
		ALLOWED_URI_REGEXP: /^(?:https?:|mailto:|\/(?!\/))/i
	});
}

export function formatShortDate(iso: string | null | undefined): string {
	if (!iso) return '';
	const datePart = iso.slice(0, 10);
	const [y, m, d] = datePart.split('-').map(Number);
	if (!y || !m || !d) return iso;
	const dt = new Date(Date.UTC(y, m - 1, d));
	return dt.toLocaleDateString(undefined, {
		month: 'short',
		day: 'numeric',
		year: 'numeric',
		timeZone: 'UTC'
	});
}

export function formatRelativeDays(daysUntil: number | null | undefined): string {
	if (daysUntil === null || daysUntil === undefined) return '';
	if (daysUntil < 0) return `${Math.abs(daysUntil)}d overdue`;
	if (daysUntil === 0) return 'Today';
	if (daysUntil === 1) return 'Tomorrow';
	if (daysUntil < 30) return `In ${daysUntil}d`;
	const months = Math.round(daysUntil / 30);
	return `In ~${months} mo`;
}
