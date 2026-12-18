import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const html = fs.readFileSync(new URL('../server/templates/index.html', import.meta.url), 'utf8');

test('hero filter buttons mark active selection when filtering', () => {
  assert.match(html, /data-hero-filter="Original"/);
  assert.match(html, /data-hero-filter="Collab"/);
  assert.match(html, /data-hero-filter="Skin"/);
  assert.match(html, /data-hero-filter="all"/);

  const start = html.indexOf('    // Hero scanning');
  const end = html.indexOf('    // Run', start);
  assert.notEqual(start, -1);
  assert.notEqual(end, -1);
  const code = html.slice(start, end);

  const makeButton = (filter) => ({
    dataset: { heroFilter: filter },
    classes: new Set(['btn', 'btn-ghost']),
    classList: {
      toggle(cls, force) {
        if (force) this._set.add(cls);
        else this._set.delete(cls);
      },
      contains(cls) {
        return this._set.has(cls);
      },
    },
  });
  const buttons = ['Original', 'Collab', 'Skin', 'all'].map((f) => {
    const b = makeButton(f);
    b.classList._set = b.classes;
    return b;
  });

  const elements = {
    'hero-list': { innerHTML: '' },
    'hero-count': { textContent: '' },
  };
  const context = {
    heroes: [
      { hero_id: 'hero1001', hero_type: 'Original', file_count: 1, status: 'Ready' },
      { hero_id: 'hero1201', hero_type: 'Collab', file_count: 2, status: 'Ready' },
    ],
    currentFilter: null,
    t: (key, ...args) => `${key}:${args.join(',')}`,
    api: async () => [],
    document: {
      getElementById: (id) => elements[id],
      querySelectorAll: (sel) => (sel === '[data-hero-filter]' ? buttons : []),
    },
  };
  vm.createContext(context);
  vm.runInContext(code, context);

  context.filterType('Collab');
  assert.equal(buttons.find((b) => b.dataset.heroFilter === 'Collab').classList.contains('btn-primary'), true);
  assert.equal(buttons.find((b) => b.dataset.heroFilter === 'all').classList.contains('btn-primary'), false);

  context.filterType(null);
  assert.equal(buttons.find((b) => b.dataset.heroFilter === 'all').classList.contains('btn-primary'), true);
  assert.equal(buttons.find((b) => b.dataset.heroFilter === 'Collab').classList.contains('btn-primary'), false);
});
