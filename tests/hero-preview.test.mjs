import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const html = fs.readFileSync(new URL('../server/templates/index.html', import.meta.url), 'utf8');

function createFakeDom() {
  const elements = new Map();
  const getEl = (id) => {
    if (!elements.has(id)) {
      const classes = new Set();
      elements.set(id, {
        id,
        innerHTML: '',
        textContent: '',
        dataset: {},
        classList: {
          add(c) { classes.add(c); },
          remove(c) { classes.delete(c); },
          toggle(c, force) {
            if (force === undefined) {
              if (classes.has(c)) classes.delete(c); else classes.add(c);
            } else if (force) classes.add(c); else classes.delete(c);
          },
          contains(c) { return classes.has(c); },
        },
      });
    }
    return elements.get(id);
  };
  return { elements, getEl };
}

function setupHeroRun(apiHandler, initialHeroes = []) {
  const start = html.indexOf('    // Hero scanning');
  const end = html.indexOf('    // Run', start);
  assert.notEqual(start, -1, 'Missing // Hero scanning marker');
  assert.notEqual(end, -1, 'Missing // Run marker');
  const code = html.slice(start, end);

  const { elements, getEl } = createFakeDom();
  getEl('hero-preview-body').classList.add('hidden');
  const calls = [];
  const alerts = [];

  const context = {
    heroes: initialHeroes.map((h) => ({ ...h })),
    currentFilter: null,
    api: async (url, method, body) => {
      calls.push({ url, method: method || 'GET', body });
      return apiHandler(url, method || 'GET', body);
    },
    t: (key, ...args) => (args.length ? `${key}:${args.join('|')}` : key),
    alert: (msg) => alerts.push(msg),
    confirm: () => true,
    encodeURIComponent,
    document: {
      getElementById: (id) => getEl(id),
      querySelectorAll: () => [],
    },
  };
  vm.createContext(context);
  vm.runInContext(code, context);
  return { context, calls, alerts, getEl };
}

test('hero card renders preview button without toggling checkbox and shows cached badge', () => {
  const { context, getEl } = setupHeroRun(async () => ({}), [
    { hero_id: 'hero10341', hero_name: '凱瑟琳皮膚', hero_type: 'Skin', file_count: 2, status: 'Ready', is_cached: true },
    { hero_id: 'hero1001', hero_name: '', hero_type: 'Original', file_count: 1, status: 'Ready', is_cached: false },
  ]);

  context.renderHeroList();
  const listHtml = getEl('hero-list').innerHTML;
  assert.match(listHtml, /event\.preventDefault\(\);event\.stopPropagation\(\);previewHero\('hero10341'\)/);
  assert.match(listHtml, /凱瑟琳皮膚/);
  assert.match(listHtml, /browser\.cached/);
});

test('previewHero expands panel, renders PNG images, updates cached flag and handles out-of-order responses', async () => {
  let resolveFirst;
  let firstStarted = false;

  const { context, calls, getEl } = setupHeroRun(async (url, method) => {
    if (url === '/api/heroes/hero10341/preview' && method === 'POST') {
      firstStarted = true;
      return new Promise((resolve) => { resolveFirst = resolve; });
    }
    if (url === '/api/heroes/hero1001/preview' && method === 'POST') {
      return {
        hero_id: 'hero1001',
        hero_name: '',
        hero_type: 'Original',
        bundle_files: ['earlyres_roles_showroles_prefabs_hero1001_1941463965.ab'],
        image_count: 1,
        images: [{ name: 'hero1001.png', rel_path: 'b/Texture2D/hero1001.png', size: 12000, url: '/api/heroes/hero1001/preview-image?path=b%2FTexture2D%2Fhero1001.png' }],
        from_cache: false,
        temp_size: 12000,
      };
    }
    if (url === '/api/hero-preview/temp-status') {
      return { cache_count: 1, file_count: 2, total_size: 1048576, items: [] };
    }
    return {};
  }, [
    { hero_id: 'hero10341', hero_name: '', hero_type: 'Skin', file_count: 2, status: 'Ready', is_cached: false },
    { hero_id: 'hero1001', hero_name: '', hero_type: 'Original', file_count: 1, status: 'Ready', is_cached: false },
  ]);

  const p1 = context.previewHero('hero10341');
  assert.equal(firstStarted, true);
  assert.equal(getEl('hero-preview-body').classList.contains('hidden'), false);

  await context.previewHero('hero1001');
  assert.match(getEl('hero-preview-content').innerHTML, /hero1001\.png/);
  assert.equal(context.heroes.find((h) => h.hero_id === 'hero1001').is_cached, true);
  assert.match(getEl('hero-preview-temp-pill').textContent, /run\.preview\.temp_status:1\|1\.0/);

  // Stale first response arrives later -> must NOT overwrite hero1001
  resolveFirst({
    hero_id: 'hero10341',
    hero_name: '',
    hero_type: 'Skin',
    bundle_files: ['a.ab', 'b.ab'],
    image_count: 1,
    images: [{ name: 'hero10341.png', rel_path: 'a/hero10341.png', size: 5000, url: '/api/heroes/hero10341/preview-image?path=a' }],
    from_cache: false,
    temp_size: 5000,
  });
  await p1;
  assert.match(getEl('hero-preview-content').innerHTML, /hero1001\.png/);
  assert.doesNotMatch(getEl('hero-preview-content').innerHTML, /hero10341\.png/);
  assert.ok(calls.some((c) => c.url === '/api/heroes/hero1001/preview'));
});

test('deleteHeroPreviewTemp removes single or all cached flags and updates pill', async () => {
  const { context, calls, getEl } = setupHeroRun(async (url, method) => {
    if (method === 'DELETE' && url.startsWith('/api/hero-preview/temp')) {
      return { status: 'ok', removed_count: 1, freed_bytes: 100 };
    }
    if (url === '/api/hero-preview/temp-status') {
      return { cache_count: 0, file_count: 0, total_size: 0, items: [] };
    }
    return {};
  }, [
    { hero_id: 'hero1001', hero_name: '', hero_type: 'Original', file_count: 1, status: 'Ready', is_cached: true },
    { hero_id: 'hero1002', hero_name: '', hero_type: 'Original', file_count: 1, status: 'Ready', is_cached: true },
  ]);

  await context.deleteHeroPreviewTemp('hero1001');
  assert.equal(context.heroes.find((h) => h.hero_id === 'hero1001').is_cached, false);
  assert.equal(context.heroes.find((h) => h.hero_id === 'hero1002').is_cached, true);

  await context.deleteHeroPreviewTemp(null);
  assert.equal(context.heroes.find((h) => h.hero_id === 'hero1002').is_cached, false);
  assert.ok(calls.some((c) => c.method === 'DELETE' && c.url === '/api/hero-preview/temp'));
  assert.match(getEl('hero-preview-temp-pill').textContent, /run\.preview\.temp_status:0\|0\.0/);
});

test('all 6 locales define run.preview keys', () => {
  const start = html.indexOf('const LOCALES = {');
  const end = html.indexOf('    let currentLang =', start);
  const locales = vm.runInNewContext(`(${html.slice(start + 'const LOCALES = '.length, end).trim().replace(/;$/, '')})`);
  const requiredKeys = [
    'run.preview.btn',
    'run.preview.title',
    'run.preview.expand',
    'run.preview.collapse',
    'run.preview.hint',
    'run.preview.loading',
    'run.preview.temp_status',
    'run.preview.clean_temp',
    'run.preview.clean_temp_confirm',
    'run.preview.delete_this_confirm',
    'run.preview.no_images',
  ];
  for (const lang of ['zh-TW', 'zh-CN', 'en', 'ja', 'ko', 'ru']) {
    for (const key of requiredKeys) {
      assert.ok(locales[lang] && locales[lang][key], `Missing ${key} in locale ${lang}`);
    }
  }
});
