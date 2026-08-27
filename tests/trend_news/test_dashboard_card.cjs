/**
 * L1: trend-news-card.js pure functions 단위 테스트.
 * Plan SC: FR-13 (복사 버튼 — clipboard API 는 브라우저에서만 검증, JSDOM 없이 pure 함수만).
 *
 * 실행: node tests/trend_news/test_dashboard_card.js
 *
 * 브라우저 의존 함수 (clipboard, fetch, document) 는 Playwright 로 별도 검증.
 */
'use strict';

const path = require('path');
const assert = require('assert');

// trend-news-card.js 모듈 require (work-dashboard-repo 절대 경로)
const cardModule = require('/Users/harvester/work-dashboard-repo/trend-news-card.js');
const { parseFrontmatter, bodyPreview, _internal } = cardModule;

let pass = 0;
let fail = 0;

function test(name, fn) {
  try {
    fn();
    console.log(`  ✅ ${name}`);
    pass++;
  } catch (e) {
    console.log(`  ❌ ${name}: ${e.message}`);
    fail++;
  }
}

console.log('\n=== trend-news-card.js Pure Functions ===\n');

// ──────────────────────────────────────────────
// parseFrontmatter
// ──────────────────────────────────────────────
test('parseFrontmatter: simple key:value', () => {
  const input = '---\nkeyword: AI 반도체\n---\n# 제목\n본문';
  const { meta, body } = parseFrontmatter(input);
  assert.strictEqual(meta.keyword, 'AI 반도체');
  assert.ok(body.startsWith('# 제목'));
});

test('parseFrontmatter: nested image_prompts', () => {
  const input = `---
keyword: AI 반도체
image_prompts:
  thumbnail: 1:1 보도사진
  visual_1: 1:1 인포그래픽
  visual_2: 1:1 사진
---
본문 시작`;
  const { meta, body } = parseFrontmatter(input);
  assert.strictEqual(meta.keyword, 'AI 반도체');
  assert.ok(typeof meta.image_prompts === 'object', 'image_prompts must be object');
  assert.strictEqual(meta.image_prompts.thumbnail, '1:1 보도사진');
  assert.strictEqual(meta.image_prompts.visual_1, '1:1 인포그래픽');
  assert.strictEqual(meta.image_prompts.visual_2, '1:1 사진');
  assert.ok(body.startsWith('본문 시작'));
});

test('parseFrontmatter: no frontmatter returns body as-is', () => {
  const input = '# 일반 마크다운\n\n본문 내용';
  const { meta, body } = parseFrontmatter(input);
  assert.deepStrictEqual(meta, {});
  assert.strictEqual(body, input);
});

test('parseFrontmatter: empty/null input safe', () => {
  const r1 = parseFrontmatter('');
  assert.deepStrictEqual(r1.meta, {});
  assert.strictEqual(r1.body, '');
  const r2 = parseFrontmatter(null);
  assert.deepStrictEqual(r2.meta, {});
});

test('parseFrontmatter: malformed frontmatter (no closing ---)', () => {
  const input = '---\nkey: value\nno closing\n# 본문';
  const { meta, body } = parseFrontmatter(input);
  // closing 없으면 frontmatter 인식 못 함 → 원본 반환
  assert.deepStrictEqual(meta, {});
  assert.strictEqual(body, input);
});

// ──────────────────────────────────────────────
// bodyPreview
// ──────────────────────────────────────────────
test('bodyPreview: short body returns as-is', () => {
  const { preview, wordCount } = bodyPreview('짧은 본문', 100);
  assert.strictEqual(preview, '짧은 본문');
  assert.strictEqual(wordCount, 5);
});

test('bodyPreview: long body truncated with ...', () => {
  const long = '가나다라마바사아자차카타파하'.repeat(30); // 약 420자
  const { preview, wordCount } = bodyPreview(long, 50);
  assert.ok(preview.endsWith('...'), 'should end with ellipsis');
  assert.ok(preview.length <= 53, `preview too long: ${preview.length}`);
  assert.strictEqual(wordCount, long.length);
});

test('bodyPreview: removes [IMAGE: ...] markers', () => {
  const input =
    '본문 1단\n\n[IMAGE: 1:1 썸네일 — desc]\n\n본문 2단\n\n[IMAGE: 1:1 시각화 — d2]\n\n본문 3단';
  const { preview } = bodyPreview(input, 1000);
  assert.ok(!preview.includes('[IMAGE:'), 'IMAGE marker should be removed');
  assert.ok(preview.includes('본문 1단'));
  assert.ok(preview.includes('본문 3단'));
});

test('bodyPreview: empty body safe', () => {
  const { preview, wordCount } = bodyPreview('', 100);
  assert.strictEqual(preview, '');
  assert.strictEqual(wordCount, 0);
});

test('bodyPreview: null body safe', () => {
  const { preview, wordCount } = bodyPreview(null, 100);
  assert.strictEqual(preview, '');
  assert.strictEqual(wordCount, 0);
});

// ──────────────────────────────────────────────
// escapeHtml
// ──────────────────────────────────────────────
test('escapeHtml: basic escapes', () => {
  const r = _internal.escapeHtml('<script>alert("xss")</script>');
  assert.ok(!r.includes('<script>'));
  assert.ok(r.includes('&lt;script&gt;'));
  assert.ok(r.includes('&quot;'));
});

test('escapeHtml: null safe', () => {
  assert.strictEqual(_internal.escapeHtml(null), '');
  assert.strictEqual(_internal.escapeHtml(undefined), '');
});

// ──────────────────────────────────────────────
// formatDate
// ──────────────────────────────────────────────
test('formatDate: ISO 8601 → YYYY-MM-DD HH:mm', () => {
  const r = _internal.formatDate('2026-05-09T09:05:42Z');
  assert.ok(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/.test(r), `bad format: ${r}`);
});

test('formatDate: empty input safe', () => {
  assert.strictEqual(_internal.formatDate(''), '');
  assert.strictEqual(_internal.formatDate(null), '');
});

// ──────────────────────────────────────────────
// 결과
// ──────────────────────────────────────────────
console.log(`\n${pass + fail} tests, ${pass} pass, ${fail} fail\n`);
process.exit(fail > 0 ? 1 : 0);
