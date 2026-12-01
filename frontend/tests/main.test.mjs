// Tests for main.js game logic that does not need a real DOM: the murder-room
// accusation derived from the user's placements (SPEC §3 rule 4).
import test from 'node:test';
import assert from 'node:assert/strict';

const { __test } = await import('../js/main.js');
const { state, derivedAccusation } = __test;

// two rooms; room 2 is the potential murder room
const PUZZLE = {
  people: [
    { id: 'suspect_1', name: 'Подозреваемый_1' },
    { id: 'suspect_2', name: 'Подозреваемый_2' },
    { id: 'victim', name: 'Убитый' },
  ],
  rooms: [
    { id: 1, cells: [{ r: 0, c: 0 }, { r: 0, c: 1 }] },
    { id: 2, cells: [{ r: 1, c: 0 }, { r: 1, c: 1 }, { r: 1, c: 2 }] },
  ],
};

const saved = { ...state };
const savedPlacements = state.placements;

test('derivedAccusation: exactly one suspect with the victim -> that suspect', () => {
  state.puzzle = PUZZLE;
  state.placements = new Map([
    ['suspect_1', { r: 0, c: 0 }],
    ['suspect_2', { r: 1, c: 1 }],
    ['victim', { r: 1, c: 0 }],
  ]);
  assert.equal(derivedAccusation(), 'suspect_2');
});

test('derivedAccusation: no suspect in the victim room -> null', () => {
  state.puzzle = PUZZLE;
  state.placements = new Map([
    ['suspect_1', { r: 0, c: 1 }],
    ['suspect_2', { r: 0, c: 0 }],
    ['victim', { r: 1, c: 2 }],
  ]);
  assert.equal(derivedAccusation(), null);
});

test('derivedAccusation: two suspects with the victim -> null (ambiguous)', () => {
  state.puzzle = PUZZLE;
  state.placements = new Map([
    ['suspect_1', { r: 1, c: 1 }],
    ['suspect_2', { r: 1, c: 2 }],
    ['victim', { r: 1, c: 0 }],
  ]);
  assert.equal(derivedAccusation(), null);
});

test('derivedAccusation: not everyone placed -> null', () => {
  state.puzzle = PUZZLE;
  state.placements = new Map([
    ['suspect_1', { r: 1, c: 1 }],
    ['victim', { r: 1, c: 0 }],
  ]);
  assert.equal(derivedAccusation(), null);
});

test('derivedAccusation: no puzzle -> null', () => {
  state.puzzle = null;
  assert.equal(derivedAccusation(), null);
});

test.afterEach(() => {
  Object.assign(state, saved);
  state.placements = savedPlacements;
});

// --- loading / waiting state (generation spinner + board lock) ---

function makeStatusStub() {
  const rec = { attrs: {} };
  rec.el = {
    textContent: '',
    classList: {
      s: new Set(),
      toggle(name, force) {
        if (Boolean(force)) this.s.add(name); else this.s.delete(name);
        return Boolean(force);
      },
    },
    setAttribute(k, v) { rec.attrs[k] = v; },
  };
  return rec;
}

function withDocumentStub(stub, fn) {
  const real = globalThis.document;
  globalThis.document = { getElementById: (id) => (id === stub.id ? stub.el : null) };
  try {
    return fn();
  } finally {
    if (real === undefined) delete globalThis.document;
    else globalThis.document = real;
  }
}

test('setStatus: busy flag drives the spinner class and aria-busy', async () => {
  const { setStatus } = __test;
  const rec = makeStatusStub();
  withDocumentStub({ id: 'status', el: rec.el }, () => {
    setStatus('Генерируем дело…', false, true);
    assert.equal(rec.el.textContent, 'Генерируем дело…');
    assert.ok(rec.el.classList.s.has('status--busy'), 'spinner class on');
    assert.ok(!rec.el.classList.s.has('status--error'));
    assert.equal(rec.attrs['aria-busy'], 'true');

    setStatus('Разместите всех людей.'); // load finished: busy cleared
    assert.ok(!rec.el.classList.s.has('status--busy'), 'spinner class off');
    assert.equal(rec.attrs['aria-busy'], 'false');

    setStatus('Не удалось загрузить пазл: boom', true);
    assert.ok(rec.el.classList.s.has('status--error'), 'error class on');
    assert.ok(!rec.el.classList.s.has('status--busy'), 'errors are not busy');
    assert.equal(rec.attrs['aria-busy'], 'false');
  });
});

test('setStatus: missing status element is a no-op (node stub flow)', async () => {
  const { setStatus } = __test;
  withDocumentStub({ id: 'nothing', el: {} }, () => {
    assert.doesNotThrow(() => setStatus('Генерируем дело…', false, true));
  });
});

test('setControlsEnabled: board lock class mirrors the enabled state', async () => {
  const { setControlsEnabled } = __test;
  const locked = [];
  const boardEl = {
    classList: {
      toggle(name, force) { locked.push([name, Boolean(force)]); return Boolean(force); },
    },
  };
  state.puzzle = null; // derivedAccusation -> null, no interference
  withDocumentStub({ id: 'board', el: boardEl }, () => {
    setControlsEnabled(false); // request in flight
    assert.deepEqual(locked.at(-1), ['board--locked', true]);
    setControlsEnabled(true); // request finished
    assert.deepEqual(locked.at(-1), ['board--locked', false]);
  });
});
