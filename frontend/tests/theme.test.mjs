// Tests for theme.js: normalization, persistence round-trip, toggling and
// application. Storage is a stub, so no browser is needed.
import test from 'node:test';
import assert from 'node:assert/strict';

const {
  THEME_KEY, normalizeTheme, loadTheme, storeTheme, oppositeTheme, applyTheme,
} = await import('../js/theme.js');

/** Map-backed localStorage stub. */
function stubStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    entries: () => [...map.entries()],
  };
}

test('THEME_KEY is the single storage key', () => {
  assert.equal(THEME_KEY, 'murdoku-theme');
});

test('normalizeTheme: only "dark" is special; everything else -> light', () => {
  assert.equal(normalizeTheme('dark'), 'dark');
  assert.equal(normalizeTheme('light'), 'light');
  assert.equal(normalizeTheme('noir'), 'light');
  assert.equal(normalizeTheme(null), 'light');
  assert.equal(normalizeTheme(undefined), 'light');
  assert.equal(normalizeTheme(''), 'light');
});

test('loadTheme reads the persisted value under THEME_KEY', () => {
  assert.equal(loadTheme(stubStorage({ 'murdoku-theme': 'dark' })), 'dark');
  assert.equal(loadTheme(stubStorage({ 'murdoku-theme': 'light' })), 'light');
  assert.equal(loadTheme(stubStorage({ 'murdoku-theme': 'junk' })), 'light',
    'invalid stored value falls back to light');
  assert.equal(loadTheme(stubStorage()), 'light', 'nothing stored -> light');
  assert.equal(loadTheme(null), 'light', 'no storage -> light');
  assert.equal(loadTheme({}), 'light', 'storage without getItem -> light');
});

test('loadTheme swallows storage failures (private mode)', () => {
  const broken = {
    getItem: () => { throw new Error('SecurityError'); },
    setItem: () => { throw new Error('SecurityError'); },
  };
  assert.equal(loadTheme(broken), 'light');
});

test('persisted choice survives a round-trip: store -> load', () => {
  const storage = stubStorage();
  storeTheme(storage, 'dark');
  assert.equal(loadTheme(storage), 'dark');
  storeTheme(storage, 'light');
  assert.equal(loadTheme(storage), 'light');
  storeTheme(storage, 'dark');
  assert.deepEqual(storage.entries(), [['murdoku-theme', 'dark']],
    'stored under THEME_KEY, normalized');
});

test('storeTheme: junk normalizes to light; broken storage is a no-op', () => {
  const storage = stubStorage();
  storeTheme(storage, 'nonsense');
  assert.deepEqual(storage.entries(), [['murdoku-theme', 'light']]);
  storeTheme(null, 'dark'); // must not throw
  const broken = { setItem: () => { throw new Error('QuotaExceeded'); } };
  storeTheme(broken, 'dark'); // must not throw
});

test('oppositeTheme toggles and normalizes', () => {
  assert.equal(oppositeTheme('light'), 'dark');
  assert.equal(oppositeTheme('dark'), 'light');
  assert.equal(oppositeTheme(undefined), 'dark', 'default light -> dark');
});

test('applyTheme sets data-theme on the document root and returns it', () => {
  const doc = { documentElement: { dataset: {} } };
  assert.equal(applyTheme(doc, 'dark'), 'dark');
  assert.equal(doc.documentElement.dataset.theme, 'dark');
  assert.equal(applyTheme(doc, 'weird'), 'light');
  assert.equal(doc.documentElement.dataset.theme, 'light');
  assert.equal(applyTheme(null, 'dark'), 'dark', 'no document -> still returns');
  assert.equal(applyTheme({}, 'dark'), 'dark', 'no documentElement -> still returns');
});
