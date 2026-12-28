import { describe, expect, it } from 'vitest';
import {
	formatRelativeDays,
	formatShortDate,
	renderMarkdown,
	safeHttpUrl
} from './markdown';

describe('renderMarkdown', () => {
	it('keeps safe internal Krakari paths without target=_blank', () => {
		const html = renderMarkdown('See [Weekly Deals](/kitchen?tab=deals) or [Vault](/vault?tab=timeline).');
		expect(html).toContain('href="/kitchen?tab=deals"');
		expect(html).toContain('href="/vault?tab=timeline"');
		expect(html).not.toContain('target="_blank"');
	});

	it('marks external https links with target=_blank and rel=noopener noreferrer', () => {
		const html = renderMarkdown('Check [USDA](https://www.usda.gov/food) for info.');
		expect(html).toContain('href="https://www.usda.gov/food"');
		expect(html).toContain('target="_blank"');
		expect(html).toContain('rel="noopener noreferrer"');
	});

	it('strips dangerous URI schemes, protocol-relative URLs, and forbidden HTML tags', () => {
		const html = renderMarkdown(
			'[xss](javascript:alert(1)) [data](data:text/html,hi) [proto](//evil.example/phish) ' +
				'<script>alert(1)</script><iframe src="https://evil.example"></iframe><img src="x" onerror="alert(1)">'
		);
		expect(html).not.toContain('javascript:');
		expect(html).not.toContain('data:text/html');
		expect(html).not.toContain('//evil.example');
		expect(html).not.toContain('<script');
		expect(html).not.toContain('<iframe');
		expect(html).not.toContain('<img');
		expect(html).not.toContain('onerror');
	});

	it('normalizes inline LaTeX fractions, temperatures, and multiplication signs', () => {
		const html = renderMarkdown(
			'Bake $1\\frac{1}{2}$ cups at $350^\\circ\\text{F}$ (2 $\\times$ 3 pan).'
		);
		expect(html).toContain('1 1/2 cups');
		expect(html).toContain('350°F');
		expect(html).toContain('2 × 3 pan');
	});
});

describe('safeHttpUrl', () => {
	it('allows valid http and https URLs and rejects unsafe or relative inputs', () => {
		expect(safeHttpUrl('https://app.example.com/auth/logout')).toBe(
			'https://app.example.com/auth/logout'
		);
		expect(safeHttpUrl('http://localhost:8000')).toBe('http://localhost:8000/');
		expect(safeHttpUrl('javascript:alert(1)')).toBeNull();
		expect(safeHttpUrl('data:text/html,hi')).toBeNull();
		expect(safeHttpUrl('/relative/path')).toBeNull();
		expect(safeHttpUrl('')).toBeNull();
		expect(safeHttpUrl(null)).toBeNull();
	});
});

describe('date formatting helpers', () => {
	it('formats ISO dates and relative day badges cleanly', () => {
		expect(formatShortDate('')).toBe('');
		expect(formatShortDate('2026-05-14T10:00:00Z')).toMatch(/May 14, 2026/);
		expect(formatRelativeDays(-3)).toBe('3d overdue');
		expect(formatRelativeDays(0)).toBe('Today');
		expect(formatRelativeDays(1)).toBe('Tomorrow');
		expect(formatRelativeDays(12)).toBe('In 12d');
		expect(formatRelativeDays(60)).toBe('In ~2 mo');
		expect(formatRelativeDays(null)).toBe('');
	});
});
