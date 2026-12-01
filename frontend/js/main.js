// App state, wiring, DOM. Placement rules and API calls live here.

import { fetchPuzzle, checkAnswer, revealSolution } from './api.js';
import { clueListToTexts } from './clues.js';
import { Board } from './board.js';
import {
  applyTheme, loadTheme, oppositeTheme, storeTheme,
} from './theme.js';

const DIFFICULTY_DEFAULT = 'medium';

// Browser chrome colors per theme (<meta name="theme-color"> refresh).
const THEME_COLORS = { light: '#f4f2ec', dark: '#141419' };

const state = {
  puzzle: null,
  token: null,
  board: null,
  placements: new Map(), // person_id -> {r, c}
  marks: new Set(),      // "r,c" marked as "no one here"
  busy: false,
  solved: false,
};

function $(id) { return document.getElementById(id); }

function personById(id) {
  return state.puzzle ? state.puzzle.people.find((p) => p.id === id) : null;
}

/** Board interactions are ignored while a request/load is in flight or solved. */
function canInteract() {
  return !state.busy && !state.solved && Boolean(state.puzzle && state.board);
}

// Test hooks (unused in the browser flow; lets node --test reach the guards).
export const __test = {
  state, canInteract, clearBoard, derivedAccusation, setStatus, setControlsEnabled,
};

function suspects() {
  return state.puzzle ? state.puzzle.people.filter((p) => p.id !== 'victim') : [];
}

function allPlaced() {
  return Boolean(state.puzzle && state.puzzle.people)
    && state.placements.size === state.puzzle.people.length;
}

// --- init ---

function init() {
  if ($('mock-hint') && window.location.search.includes('mock=1')) {
    $('mock-hint').hidden = false;
  }
  initTheme();
  $('new-game') && $('new-game').addEventListener('click', newGame);
  $('overlay-new-game') && $('overlay-new-game').addEventListener('click', () => {
    hideOverlay();
    newGame();
  });
  $('accuse') && $('accuse').addEventListener('click', accuse);
  $('clear-board') && $('clear-board').addEventListener('click', clearBoard);
  $('show-solution') && $('show-solution').addEventListener('click', giveUp);
  newGame();
}

// --- theme toggle ---

/** localStorage or null (node, private mode): theme still works, just not persisted. */
function themeStorage() {
  return typeof localStorage !== 'undefined' ? localStorage : null;
}

function syncThemeChrome(theme) {
  const dark = theme === 'dark';
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute('content', THEME_COLORS[theme]);
  const button = $('theme-toggle');
  if (button) {
    const label = dark ? 'Включить светлую тему' : 'Включить тёмную тему';
    button.setAttribute('aria-pressed', dark ? 'true' : 'false');
    button.setAttribute('aria-label', label);
    button.title = label;
  }
}

function initTheme() {
  // The stored choice is already pre-painted by the inline snippet in
  // index.html (main.js is deferred); re-apply + wire the toggle here.
  const theme = applyTheme(document, loadTheme(themeStorage()));
  syncThemeChrome(theme);
  $('theme-toggle') && $('theme-toggle').addEventListener('click', () => {
    const next = oppositeTheme(document.documentElement.dataset.theme);
    applyTheme(document, next);
    storeTheme(themeStorage(), next); // persisted under THEME_KEY (js/theme.js)
    syncThemeChrome(next);
  });
}

// --- game lifecycle ---

async function newGame() {
  if (state.busy) return;
  state.busy = true;
  hideOverlay();
  // Generation can take seconds (seeded expert, pool-empty fallback): keep
  // the wait visible (spinner) and the whole game locked while in flight.
  setStatus('Генерируем дело…', false, true);
  setControlsEnabled(false);
  try {
    const difficulty = ($('difficulty') && $('difficulty').value) || DIFFICULTY_DEFAULT;
    const { puzzle, token } = await fetchPuzzle(difficulty);
    state.puzzle = puzzle;
    state.token = token;
    state.placements = new Map();
    state.marks = new Set();
    state.solved = false;
    renderBoard();
    renderClues();
    renderPalette();
    setStatus('Разместите всех людей: обвиняемым станет тот, кто наедине с убитым.');
  } catch (err) {
    setStatus('Не удалось загрузить пазл: ' + err.message, true);
  } finally {
    state.busy = false;
    setControlsEnabled(true);
    updateControls();
  }
}

function setControlsEnabled(enabled) {
  if ($('difficulty')) $('difficulty').disabled = !enabled;
  if ($('new-game')) $('new-game').disabled = !enabled;
  if ($('accuse')) $('accuse').disabled = !enabled || !canAccuse();
  if ($('clear-board')) $('clear-board').disabled = !enabled || !hasBoardProgress();
  if ($('show-solution')) $('show-solution').disabled = !enabled;
  // Visual lock: dim the board and ignore its pointer events while a request
  // is in flight (generation / check / reveal).
  const board = $('board');
  if (board && board.classList && typeof board.classList.toggle === 'function') {
    board.classList.toggle('board--locked', !enabled);
  }
}

function renderBoard() {
  const container = $('board');
  if (!container) return;
  if (state.board) state.board.destroy(); // stop the previous resize observer
  state.board = new Board(container, state.puzzle, {
    onDrop: tryPlace,
    onPlacedClick: returnToPalette,
    onCellClick: toggleMark,
    canDrag: (personId) => canInteract() && !state.placements.has(personId),
  });
  // Scale the board to the available space (full-viewport layout); the
  // observer keeps refitting while the window/area resizes.
  const area = $('board-wrap');
  if (area) state.board.observeArea(area);
}

function renderClues() {
  const list = $('clues');
  if (!list) return;
  list.innerHTML = '';
  const peopleMap = new Map(state.puzzle.people.map((p) => [p.id, p]));
  const roomsMap = new Map(state.puzzle.rooms.map((room) => [room.id, room]));
  let texts;
  try {
    texts = clueListToTexts(state.puzzle.clues, peopleMap, roomsMap);
  } catch (err) {
    // fall back to per-clue rendering so the error line names the culprit
    texts = [];
    for (const clue of state.puzzle.clues) {
      try {
        texts.push(clueListToTexts([clue], peopleMap, roomsMap)[0]);
      } catch (inner) {
        texts.push('Неизвестная подсказка (' + inner.message + ')');
      }
    }
  }
  for (const [i, text] of texts.entries()) {
    const li = document.createElement('li');
    li.textContent = text;
    li.style.setProperty('--i', String(i)); // stagger for the entry animation
    list.appendChild(li);
  }
}

function renderPalette() {
  const palette = $('palette');
  if (!palette || !state.board) return;
  palette.innerHTML = '';
  for (const [i, person] of state.puzzle.people.entries()) {
    const chip = state.board.makePaletteChip(person);
    chip.style.setProperty('--i', String(i)); // stagger for the entry animation
    palette.appendChild(chip);
  }
  refreshPaletteChips();
}

function refreshPaletteChips() {
  const palette = $('palette');
  if (!palette || !state.board) return;
  for (const chip of palette.querySelectorAll('.chip')) {
    const id = chip.dataset.personId;
    chip.classList.toggle('chip--placed', state.placements.has(id));
  }
}

// --- board interactions ---

/** Drop a palette chip onto (r, c); silently ignored on illegal targets. */
function tryPlace(personId, r, c) {
  const board = state.board;
  if (!canInteract()) return;
  if (state.placements.has(personId)) return;
  if (!board.canDropAt(r, c)) return;    // void / full object / occupied
  state.placements.set(personId, { r, c });
  board.setMark(r, c, false);
  state.marks.delete(`${r},${c}`);
  board.placePerson(r, c, personById(personId));
  board.clearMisplaced();
  refreshPaletteChips();
  updateControls();
}

/** Click a placed portrait -> back to the palette. */
function returnToPalette(personId) {
  const board = state.board;
  if (!canInteract()) return;
  const pos = state.placements.get(personId);
  if (!pos) return;
  state.placements.delete(personId);
  board.removePerson(personId);
  board.clearMisplaced();
  refreshPaletteChips();
  updateControls();
}

/**
 * «Очистить поле»: every person back to the palette, all ✕ marks dropped.
 * @returns {boolean} true when something was actually cleared
 */
function clearBoard() {
  if (!canInteract()) return false;
  if (!hasBoardProgress()) return false;
  const board = state.board;
  for (const personId of [...state.placements.keys()]) {
    board.removePerson(personId);
  }
  state.placements.clear();
  dropAllMarks();
  board.clearMisplaced();
  refreshPaletteChips();
  updateControls();
  return true;
}

/** True when the board holds at least one placement or ✕ mark. */
function hasBoardProgress() {
  return state.placements.size > 0 || state.marks.size > 0;
}

/** Remove every ✕ mark from the board and the state. */
function dropAllMarks() {
  for (const key of state.marks) {
    const [r, c] = key.split(',').map(Number);
    state.board.setMark(r, c, false);
  }
  state.marks.clear();
}

/** Click an empty cell -> toggle the red «✕» («здесь никого»). */
function toggleMark(r, c) {
  const board = state.board;
  if (!canInteract()) return;
  if (placedAt(r, c) || board.isFullObject(r, c)) return;
  const k = `${r},${c}`;
  const marked = !state.marks.has(k);
  if (marked) state.marks.add(k); else state.marks.delete(k);
  board.setMark(r, c, marked);
  updateControls();
}

function placedAt(r, c) {
  for (const pos of state.placements.values()) {
    if (pos.r === r && pos.c === c) return true;
  }
  return false;
}

// --- accusation ---

/** Room id at (r, c) per the puzzle layout, or null for voids/off-field. */
function roomIdAt(puzzle, r, c) {
  for (const room of puzzle.rooms) {
    for (const cell of room.cells) {
      if (cell.r === r && cell.c === c) return room.id;
    }
  }
  return null;
}

/**
 * The suspect alone with the victim per the USER's placements (SPEC §3
 * murder-room rule): exactly one suspect in the victim's room.
 * @returns {string|null} suspect id, or null when the invariant does not hold
 */
function derivedAccusation() {
  if (!state.puzzle || !allPlaced()) return null;
  const victimCell = state.placements.get('victim');
  if (!victimCell) return null;
  const victimRoom = roomIdAt(state.puzzle, victimCell.r, victimCell.c);
  if (victimRoom === null) return null;
  const inside = suspects().filter((p) => {
    const pos = state.placements.get(p.id);
    return roomIdAt(state.puzzle, pos.r, pos.c) === victimRoom;
  });
  return inside.length === 1 ? inside[0].id : null;
}

function canAccuse() {
  return derivedAccusation() !== null;
}

/** Refresh the enable/disable state and labels of every action button. */
function updateControls() {
  const accuse = $('accuse');
  const hint = $('accuse-hint');
  const accusedId = derivedAccusation();
  if (accuse) {
    const person = accusedId ? personById(accusedId) : null;
    accuse.textContent = person ? `Обвинить: ${person.name}` : 'Обвинить';
    accuse.disabled = state.busy || state.solved || !canAccuse();
  }
  if (hint) {
    let text = '';
    if (!state.solved && state.puzzle) {
      if (!allPlaced()) text = 'Разместите всех людей, чтобы обвинить.';
      else if (accusedId === null) {
        text = 'Обвинение недоступно: наедине с убитым должен быть ровно один подозреваемый.';
      }
    }
    hint.textContent = text;
    hint.hidden = !text;
  }
  const clear = $('clear-board');
  if (clear) clear.disabled = !canInteract() || !hasBoardProgress();
  const reveal = $('show-solution');
  if (reveal) reveal.disabled = !canInteract();
}

/** «Показать решение»: give up, reveal the answer, end the game. */
async function giveUp() {
  if (!canInteract()) return;
  if (!window.confirm('Сдаться и показать решение?')) return;
  state.busy = true;
  setControlsEnabled(false);
  setStatus('Получаем решение…', false, true);
  try {
    const { solution, killer_id } = await revealSolution(state.token);
    dropAllMarks();
    applyReveal(solution);
    const killer = personById(killer_id);
    setStatus(`Убийца — ${killer ? killer.name : killer_id}. Решение показано.`);
  } catch (err) {
    setStatus('Не удалось получить решение: ' + err.message, true);
  } finally {
    state.busy = false;
    setControlsEnabled(true);
    updateControls();
  }
}

/** Render the reveal placement and end the game (only after a success). */
function applyReveal(solution) {
  state.board.showSolution(solution);
  // Keep the app state coherent with what the board now shows: everyone is
  // placed at the revealed solution, so palette chips all look placed.
  state.placements = new Map(Object.entries(solution).map(
    ([pid, rc]) => [pid, { r: rc[0], c: rc[1] }]));
  refreshPaletteChips();
  state.solved = true;
}

async function accuse() {
  if (state.busy || state.solved || !canAccuse()) return;
  const accusationId = derivedAccusation();
  if (accusationId === null) return; // do not send the request
  const placements = state.puzzle.people.map((p) => {
    const pos = state.placements.get(p.id);
    return { person_id: p.id, r: pos.r, c: pos.c };
  });
  state.busy = true;
  setControlsEnabled(false);
  setStatus('Проверяем…', false, true);
  try {
    const result = await checkAnswer(state.token, placements, accusationId);
    if (result.won) {
      state.solved = true;
      if (result.alternative) {
        // Alternative-but-valid arrangement: keep the player's board on
        // screen instead of overwriting it with the server's solution.
        const killer = personById(accusationId);
        setStatus(`Расстановка верна (альтернативная). Убийца — ${killer ? killer.name : accusationId}.`);
      } else {
        state.board.showSolution(result.solution);
        setStatus('');
      }
      showOverlay(accusationId);
    } else if (result.misplaced_person_id) {
      state.board.clearMisplaced();
      state.board.setMisplaced(result.misplaced_person_id, true);
      const person = personById(result.misplaced_person_id);
      setStatus(`${person ? person.name : 'Человек'} не на своём месте.`);
    } else if (result.correct_accusation === false) {
      setStatus('Все люди на своих местах, но убийца указан неверно.');
    } else {
      setStatus('Проверка не пройдена.');
    }
  } catch (err) {
    setStatus('Ошибка проверки: ' + err.message, true);
  } finally {
    state.busy = false;
    setControlsEnabled(true);
    updateControls();
  }
}

// --- overlay / status ---

function showOverlay(killerId) {
  const overlay = $('overlay');
  const killer = personById(killerId);
  if ($('killer-name')) $('killer-name').textContent = killer ? killer.name : killerId;
  if (overlay) overlay.hidden = false;
}

function hideOverlay() {
  const overlay = $('overlay');
  if (overlay) overlay.hidden = true;
}

function setStatus(text, isError = false, busy = false) {
  const status = $('status');
  if (!status) return;
  status.textContent = text;
  status.classList.toggle('status--error', Boolean(isError));
  status.classList.toggle('status--busy', Boolean(busy));
  if (typeof status.setAttribute === 'function') {
    status.setAttribute('aria-busy', busy ? 'true' : 'false');
  }
}

// Browser entry point only; node --test imports main.js for the test hooks
// (no `window` there, so init is skipped).
if (typeof window !== 'undefined') {
  init();
}
