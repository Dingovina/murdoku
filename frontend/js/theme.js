// Theme (light / dark noir): persistence and application. Storage is
// injectable so node --test can cover the logic without a browser; the
// browser wiring (toggle button, meta refresh) lives in main.js.

export const THEME_KEY = 'murdoku-theme';

/** Only 'dark' and 'light' are valid; anything else (null, junk) -> 'light'. */
export function normalizeTheme(value) {
  return value === 'dark' ? 'dark' : 'light';
}

/**
 * Read the persisted theme. A missing/broken storage (private mode, disabled
 * site data) falls back to 'light' — the visual default.
 * @param {Storage|null} storage
 * @returns {'light'|'dark'}
 */
export function loadTheme(storage) {
  if (!storage || typeof storage.getItem !== 'function') return 'light';
  try {
    return normalizeTheme(storage.getItem(THEME_KEY));
  } catch {
    return 'light';
  }
}

/** Persist the theme; storage errors are swallowed (theme still applies). */
export function storeTheme(storage, theme) {
  if (!storage || typeof storage.setItem !== 'function') return;
  try {
    storage.setItem(THEME_KEY, normalizeTheme(theme));
  } catch {
    /* private mode / quota: keep the in-memory theme only */
  }
}

/** The other theme ('dark' -> 'light', anything else -> 'dark'). */
export function oppositeTheme(theme) {
  return normalizeTheme(theme) === 'dark' ? 'light' : 'dark';
}

/**
 * Apply a theme by setting data-theme on the document root (<html>), which
 * the stylesheet keys off (html[data-theme="dark"]). Returns the applied
 * theme. Missing documentElement is tolerated (defensive in stubs).
 * @param {{documentElement?: {dataset?: object}}} doc
 * @param {string} theme
 * @returns {'light'|'dark'}
 */
export function applyTheme(doc, theme) {
  const t = normalizeTheme(theme);
  const root = doc && doc.documentElement;
  if (root && root.dataset) root.dataset.theme = t;
  return t;
}
