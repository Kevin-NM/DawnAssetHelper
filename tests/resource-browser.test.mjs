import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const html = fs.readFileSync(new URL('../server/templates/index.html', import.meta.url), 'utf8');

function extractBlock(startMarker, endMarker) {
  const start = html.indexOf(startMarker);
  const end = html.indexOf(endMarker, start);
  assert.notEqual(start, -1, `Missing marker: ${startMarker}`);
  assert.notEqual(end, -1, `Missing marker: ${endMarker}`);
  return html.slice(start, end);
}

function createFakeDom(initialValues = {}) {
  const elements = new Map();
  const getEl = (id) => {
    if (!elements.has(id)) {
      elements.set(id, {
        id,
        innerHTML: '',
        textContent: '',
        value: initialValues[id] ?? '',
        disabled: false,
        dataset: {},
        classList: {
          classes: new Set(),
          add(c) { this.classes.add(c); },
          remove(c) { this.classes.delete(c); },
          toggle(c, force) {
            if (force === undefined) {
              if (this.classes.has(c)) this.classes.delete(c); else this.classes.add(c);
            } else if (force) this.classes.add(c); else this.classes.delete(c);
          },
          contains(c) { return this.classes.has(c); },
        },
      });
    }
    return elements.get(id);
  };
  return { elements, getEl };
}

function setupBrowser(apiHandler, options = {}) {
  const code = extractBlock('    // Resource Browser', '    // End Resource Browser');
  const { elements, getEl } = createFakeDom(options.inputs || {});
  const calls = [];
  const alerts = [];
  const logs = [];
  const tabs = [];
  const checkboxes = options.checkboxes || [];

  const context = {
    api: async (url, method, body) => {
      calls.push({ url, method: method || 'GET', body });
      return apiHandler(url, method || 'GET', body);
    },
    t: (key, ...args) => {
      let s = key;
      args.forEach((v, i) => { s += `:${v}`; });
      return s;
    },
    alert: (msg) => alerts.push(msg),
    confirm: () => options.confirm !== false,
    appendLog: (msg) => logs.push(msg),
    switchTab: (name) => tabs.push(name),
    setTimeout: (fn) => { fn(); return 1; },
    clearTimeout: () => {},
    encodeURIComponent,
    document: {
      getElementById: (id) => getEl(id),
      querySelectorAll: (selector) => {
        if (selector === '.browser-spine-cb:checked') return checkboxes.filter((c) => c.checked);
        if (selector === '.browser-spine-cb') return checkboxes;
        return [];
      },
    },
  };
  vm.createContext(context);
  vm.runInContext(code, context);
  return { context, calls, alerts, logs, tabs, elements, getEl };
}

test('loads files with query/category/sort/page params and renders counts and cache indicator', async () => {
  const { context, calls, getEl } = setupBrowser(async (url) => {
    if (url.startsWith('/api/resource-browser/files')) {
      return {
        folder: 'C:\\game\\ab',
        total_files: 11921,
        counts: { all: 11921, spine: 295, hero: 150, activity: 60, other: 11416 },
        filtered_count: 295,
        page: 1,
        page_size: 100,
        total_pages: 3,
        items: [
          {
            filename: 'activities_spine_halloween_1.ab',
            size: 2097152,
            modified: 1700000000,
            tags: ['spine', 'activity'],
            cache_key: 'activities_spine_halloween_1_abcdef12',
            is_cached: true,
          },
        ],
      };
    }
    return {};
  });

  await context.setBrowserCategory('spine');
  assert.equal(calls.length, 1);
  assert.match(calls[0].url, /category=spine/);
  assert.match(calls[0].url, /page=1/);
  assert.match(getEl('browser-folder-path').textContent, /C:\\game\\ab/);
  assert.match(getEl('browser-file-list').innerHTML, /activities_spine_halloween_1\.ab/);
  assert.match(getEl('browser-file-list').innerHTML, /browser\.cached/);
  assert.match(getEl('browser-pagination-info').textContent, /295/);
});

test('clicking a file triggers POST /api/resource-browser/preview and renders Spine cards + unmatched images', async () => {
  const { context, calls, getEl } = setupBrowser(async (url, method) => {
    if (url === '/api/resource-browser/preview' && method === 'POST') {
      return {
        cache_key: 'nora_12345678',
        filename: 'activities_spine_nora.ab',
        from_cache: false,
        extracted_at: '2026-12-01T15:00:00',
        temp_size: 524288,
        preview_dir: 'D:\\out\\temp\\browser_preview\\nora_12345678\\raw',
        image_count: 2,
        spine_count: 1,
        complete_spine_count: 1,
        spine_items: [
          {
            item_id: 'nora_skin',
            stem: 'nora_skin',
            default_export_id: 'nora_skin',
            has_skeleton: true,
            has_atlas: true,
            has_texture: true,
            complete: true,
            preview_image_url: '/api/resource-browser/preview-image?key=nora_12345678&path=Texture2D%2Fnora.png',
          },
        ],
        unmatched_images: [
          { name: 'bg.png', rel_path: 'Texture2D/bg.png', size: 1024, url: '/api/resource-browser/preview-image?key=nora_12345678&path=Texture2D%2Fbg.png' },
        ],
        all_images: [
          { name: 'nora.png', rel_path: 'Texture2D/nora.png', size: 2048, url: '/api/resource-browser/preview-image?key=nora_12345678&path=Texture2D%2Fnora.png' },
          { name: 'bg.png', rel_path: 'Texture2D/bg.png', size: 1024, url: '/api/resource-browser/preview-image?key=nora_12345678&path=Texture2D%2Fbg.png' },
        ],
      };
    }
    if (url === '/api/resource-browser/temp-status') {
      return { cache_count: 1, file_count: 4, total_size: 524288, items: [] };
    }
    return { items: [], counts: { all: 0, spine: 0, hero: 0, activity: 0, other: 0 }, total_files: 0, filtered_count: 0, page: 1, total_pages: 1 };
  });

  await context.previewBrowserFile('activities_spine_nora.ab', false);
  const previewCall = calls.find((c) => c.url === '/api/resource-browser/preview');
  assert.ok(previewCall);
  assert.equal(previewCall.body.filename, 'activities_spine_nora.ab');
  assert.match(getEl('browser-preview-panel').innerHTML, /nora_skin/);
  assert.match(getEl('browser-preview-panel').innerHTML, /bg\.png/);
});

test('export validates custom export ID against [A-Za-z0-9_-]+ before posting to /api/resource-browser/export-gif', async () => {
  const { context, calls, alerts, tabs, getEl } = setupBrowser(async (url, method) => {
    if (url === '/api/resource-browser/preview' && method === 'POST') {
      return {
        cache_key: 'skin_12345678',
        filename: 'skin.ab',
        from_cache: true,
        temp_size: 1024,
        preview_dir: 'D:\\out\\raw',
        image_count: 1,
        spine_count: 1,
        complete_spine_count: 1,
        spine_items: [{
          item_id: 'skin',
          stem: 'skin',
          default_export_id: 'skin',
          has_skeleton: true,
          has_atlas: true,
          has_texture: true,
          complete: true,
          preview_image_url: '/img.png',
        }],
        unmatched_images: [],
        all_images: [{ name: 'skin.png', rel_path: 'skin.png', size: 100, url: '/img.png' }],
      };
    }
    if (url === '/api/resource-browser/export-gif' && method === 'POST') {
      return { status: 'started', hero_count: 1, hero_ids: ['valid_skin_01'], mode: 'browser_gif' };
    }
    return { cache_count: 1, file_count: 1, total_size: 1024, items: [], counts: { all: 0, spine: 0, hero: 0, activity: 0, other: 0 }, total_files: 0, filtered_count: 0, page: 1, total_pages: 1 };
  });

  await context.previewBrowserFile('skin.ab', false);

  getEl('browser-export-id-skin').value = '../bad id!';
  await context.exportBrowserSpine(['skin']);
  assert.equal(alerts.length, 1);
  assert.equal(calls.filter((c) => c.url === '/api/resource-browser/export-gif').length, 0);

  getEl('browser-export-id-skin').value = 'valid_skin_01';
  await context.exportBrowserSpine(['skin']);
  const exportCall = calls.find((c) => c.url === '/api/resource-browser/export-gif');
  assert.ok(exportCall);
  assert.deepEqual(JSON.parse(JSON.stringify(exportCall.body)), {
    cache_key: 'skin_12345678',
    item_ids: ['skin'],
    custom_ids: { skin: 'valid_skin_01' },
  });
  assert.deepEqual(tabs, ['run']);
});

test('delete single and clean-all temp call DELETE endpoints and refresh temp status & file list', async () => {
  const { context, calls } = setupBrowser(async (url, method) => {
    if (method === 'DELETE') return { status: 'ok', removed_count: 1, freed_bytes: 2048 };
    if (url === '/api/resource-browser/temp-status') return { cache_count: 0, file_count: 0, total_size: 0, items: [] };
    return { items: [], counts: { all: 0, spine: 0, hero: 0, activity: 0, other: 0 }, total_files: 0, filtered_count: 0, page: 1, total_pages: 1 };
  });

  await context.deleteBrowserTemp('abc_12345678');
  assert.ok(calls.some((c) => c.url === '/api/resource-browser/temp/abc_12345678' && c.method === 'DELETE'));
  assert.ok(calls.some((c) => c.url === '/api/resource-browser/temp-status'));

  calls.length = 0;
  await context.deleteBrowserTemp(null);
  assert.ok(calls.some((c) => c.url === '/api/resource-browser/temp' && c.method === 'DELETE'));
  assert.ok(calls.some((c) => c.url.startsWith('/api/resource-browser/files')));
});

test('stale out-of-order preview response does not overwrite newer selection or clear loading state', async () => {
  let resolveA;
  let resolveB;
  const { context, getEl } = setupBrowser((url, method, body) => {
    if (url === '/api/resource-browser/preview' && method === 'POST') {
      if (body.filename === 'slow_a.ab') {
        return new Promise((r) => { resolveA = r; });
      }
      if (body.filename === 'fast_b.ab') {
        return new Promise((r) => { resolveB = r; });
      }
    }
    if (url === '/api/resource-browser/temp-status') {
      return Promise.resolve({ cache_count: 1, file_count: 1, total_size: 100, items: [] });
    }
    return Promise.resolve({ items: [], counts: { all: 0, spine: 0, hero: 0, activity: 0, other: 0 }, total_files: 0, filtered_count: 0, page: 1, total_pages: 1 });
  });

  const pA = context.previewBrowserFile('slow_a.ab', false);
  const pB = context.previewBrowserFile('fast_b.ab', false);

  resolveB({
    cache_key: 'b_key',
    filename: 'fast_b.ab',
    from_cache: true,
    temp_size: 100,
    preview_dir: 'D:\\b',
    image_count: 1,
    spine_count: 1,
    complete_spine_count: 1,
    spine_items: [{ item_id: 'b_skin', stem: 'b_skin', default_export_id: 'b_skin', has_skeleton: true, has_atlas: true, has_texture: true, complete: true, preview_image_url: '/b.png' }],
    unmatched_images: [],
    all_images: [{ name: 'b.png', rel_path: 'b.png', size: 10, url: '/b.png' }],
  });
  await pB;
  assert.match(getEl('browser-preview-panel').innerHTML, /fast_b\.ab/);

  // Slow A resolves AFTER B — must NOT overwrite B's preview!
  resolveA({
    cache_key: 'a_key',
    filename: 'slow_a.ab',
    from_cache: false,
    temp_size: 200,
    preview_dir: 'D:\\a',
    image_count: 1,
    spine_count: 1,
    complete_spine_count: 1,
    spine_items: [{ item_id: 'a_skin', stem: 'a_skin', default_export_id: 'a_skin', has_skeleton: true, has_atlas: true, has_texture: true, complete: true, preview_image_url: '/a.png' }],
    unmatched_images: [],
    all_images: [{ name: 'a.png', rel_path: 'a.png', size: 10, url: '/a.png' }],
  });
  await pA;

  assert.match(getEl('browser-preview-panel').innerHTML, /fast_b\.ab/);
  assert.doesNotMatch(getEl('browser-preview-panel').innerHTML, /slow_a\.ab/);
});

test('all 6 locales define tab.browser and core browser.* keys', () => {
  const localesBlock = extractBlock('    const LOCALES = {', '    let currentLang =');
  const ctx = {};
  vm.createContext(ctx);
  vm.runInContext(localesBlock + '\nthis.LOCALES = LOCALES;', ctx);

  const requiredKeys = [
    'tab.browser',
    'browser.title',
    'browser.search_placeholder',
    'browser.cat.all',
    'browser.cat.spine',
    'browser.cat.hero',
    'browser.cat.activity',
    'browser.cat.other',
    'browser.clean_temp',
    'browser.export_gif',
    'browser.repreview',
    'browser.delete_this_temp',
  ];
  for (const lang of ['zh-TW', 'zh-CN', 'en', 'ja', 'ko', 'ru']) {
    assert.ok(ctx.LOCALES[lang], `Missing locale ${lang}`);
    for (const key of requiredKeys) {
      assert.ok(ctx.LOCALES[lang][key], `Locale ${lang} missing key ${key}`);
    }
  }
});

test('full page script initializes cleanly without TDZ ReferenceError when applyLang runs before Resource Browser block', () => {
  const scriptStart = html.lastIndexOf('<script>') + '<script>'.length;
  const scriptEnd = html.lastIndexOf('</script>');
  const fullScript = html.slice(scriptStart, scriptEnd);
  const { getEl } = createFakeDom();

  const ctx = {
    window: { isSecureContext: true, addEventListener() {} },
    navigator: { language: 'zh-TW' },
    location: { host: '127.0.0.1:8000' },
    localStorage: { getItem: () => null, setItem() {} },
    WebSocket: class { constructor() {} },
    fetch: () => Promise.resolve({ ok: true, text: async () => '{}' }),
    setInterval: () => 1,
    setTimeout: () => 1,
    clearTimeout: () => {},
    alert: () => {},
    confirm: () => true,
    encodeURIComponent,
    document: {
      documentElement: { className: '', lang: '' },
      getElementById: (id) => getEl(id),
      querySelector: () => null,
      querySelectorAll: () => [],
      createElement: () => ({ className: '', textContent: '', style: {} }),
    },
  };
  vm.createContext(ctx);
  assert.doesNotThrow(() => vm.runInContext(fullScript, ctx));
  assert.equal(typeof ctx.browserState, 'object');
  assert.equal(ctx.browserState.category, 'all');
});
