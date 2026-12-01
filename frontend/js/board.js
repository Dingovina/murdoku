// Board rendering + Pointer Events drag & drop. DOM-only logic; placement
// rules (occupied/full/void) are decided by main.js via handlers.

import { portraitOf, portraitSvg } from './portraits.js';

// Object type registry: inline SVG line icons and mergeability (SPEC §2).
// Every icon is a minimal stroke silhouette on a 24x24 viewBox, painted with
// stroke="currentColor" so CSS controls the color; size is driven by --cell.
const svgOpen = (stroke) => '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor"'
  + ` stroke-width="${stroke}" stroke-linecap="round" stroke-linejoin="round"`
  + ' aria-hidden="true">';
const svg = (body, stroke = 1.8) => svgOpen(stroke) + body + '</svg>';

const OBJECT_ICONS = {
  table: svg(
    '<rect x="4" y="8.5" width="16" height="3.5" rx="1.2"/>'
    + '<path d="M6.5 12v7M17.5 12v7"/>'),
  tv: svg(
    '<rect x="3.5" y="5" width="17" height="11.5" rx="1.6"/>'
    + '<path d="M12 16.5v3M8.5 19.5h7"/>'),
  wardrobe: svg(
    '<rect x="5.5" y="4" width="13" height="16" rx="1.2"/>'
    + '<path d="M12 4v16M9.8 11v2.5M14.2 11v2.5"/>'),
  fridge: svg(
    '<rect x="6" y="3.5" width="12" height="17" rx="1.6"/>'
    + '<path d="M6 9.5h12M14.6 6.2v1.8M14.6 12.2v2.6"/>'),
  bed: svg(
    '<path d="M4.5 5.5V17"/>'
    + '<path d="M4.5 12.5h13.5a1.5 1.5 0 0 1 1.5 1.5v3"/>'
    + '<path d="M7.5 9.5h3"/>'),
  // Inner stripes thin out (1.5) so they do not clog at the partial-corner
  // size (0.34x cell); the outline keeps the base weight.
  carpet: svg(
    '<rect x="4.5" y="5.5" width="15" height="13" rx="1.5"/>'
    + '<path stroke-width="1.5" d="M7.5 8.5h9M7.5 12h9M7.5 15.5h9"/>'),
  // The curled arms of seat icons self-intersect at small sizes; a heavier
  // stroke turns them into a deliberate solid silhouette.
  armchair: svg(
    '<path d="M7 12V7a1.5 1.5 0 0 1 1.5-1.5h7A1.5 1.5 0 0 1 17 7v5"/>'
    + '<path d="M5.5 17.5v-4.6a1.8 1.8 0 0 1 3.6 0v1.6h5.8v-1.6a1.8 1.8 0 0 1 3.6 0v4.6z"/>'
    + '<path d="M6.5 17.5v2M17.5 17.5v2"/>', 2),
  sofa: svg(
    '<path d="M5.5 12V8.5A1.5 1.5 0 0 1 7 7h10a1.5 1.5 0 0 1 1.5 1.5V12"/>'
    + '<path d="M3.5 17v-3.6a1.9 1.9 0 0 1 3.8 0v1.1h9.4v-1.1a1.9 1.9 0 0 1 3.8 0V17z"/>'
    + '<path d="M4.5 17v2.5M19.5 17v2.5M12 14.5v-1.6"/>', 2),
};
const MERGEABLE = new Set(['table', 'carpet']);

// Per-room accent hues: a curated cycle of quiet pastels (full-hue id*47
// produced garish stops like pure lime). Saturation/lightness live in CSS
// (theme-dependent: pale tints on light, deep muted panels on dark).
const ROOM_HUES = [210, 22, 130, 328, 45, 262, 165, 95];

/** Deterministic accent hue for a room id (cycles through ROOM_HUES). */
export function roomHue(roomId) {
  const id = Number(roomId);
  const i = Number.isFinite(id) ? id - 1 : 0;
  return ROOM_HUES[((i % ROOM_HUES.length) + ROOM_HUES.length) % ROOM_HUES.length];
}

/** Write a CSS custom property, tolerating plain-object style stubs in tests. */
function setStyleVar(el, name, value) {
  if (typeof el.style.setProperty === 'function') el.style.setProperty(name, value);
  else el.style[name] = value;
}

/** Inline SVG markup for an object type, or null for unknown types. */
export function objectIcon(type) {
  return Object.prototype.hasOwnProperty.call(OBJECT_ICONS, type)
    ? OBJECT_ICONS[type]
    : null;
}

// Dynamic cell sizing: the board scales to the space it gets (full-viewport
// 16:9 layout), clamped so cells stay usable.
export const CELL_MIN = 40;
export const CELL_MAX = 96;

/**
 * Largest cell size that fits availW x availH with cols x rows cells.
 * @returns {number|null} px (integer), clamped to [min, max]; null when the
 *   area is not measurable yet (no layout, stub DOM, zero size).
 */
export function computeCellSize(availW, availH, cols, rows, min = CELL_MIN, max = CELL_MAX) {
  if (!(availW > 0) || !(availH > 0) || !(cols > 0) || !(rows > 0)) return null;
  const fit = Math.floor(Math.min(availW / cols, availH / rows));
  return Math.max(min, Math.min(max, fit));
}

export class Board {
  /**
   * @param {HTMLElement} container
   * @param {object} puzzle SPEC §4 puzzle JSON
   * @param {{onDrop?: Function, onPlacedClick?: Function, onCellClick?: Function,
   *          canDrag?: Function}} handlers
   */
  constructor(container, puzzle, handlers = {}) {
    this.container = container;
    this.puzzle = puzzle;
    this.handlers = handlers;
    this.locked = false;
    this.cellEls = new Map(); // "r,c" -> element
    this.chipByPerson = new Map(); // person_id -> chip element
    this.chipCell = new Map(); // person_id -> {r, c} (occupied cells)
    this.ghost = null;
    this._resizeObserver = null;
    this._computeDerived();
    this.render();
  }

  /** Set the `--cell` custom property (px) on the board container. */
  setCellSize(px) {
    const pxStr = `${px}px`;
    if (typeof this.container.style.setProperty === 'function') {
      this.container.style.setProperty('--cell', pxStr);
    } else {
      this.container.style['--cell'] = pxStr; // DOM stub in tests
    }
    return px;
  }

  /**
   * Compute and apply the cell size for the given board area element
   * (the wrap the grid lives in). Accounts for the area's padding and the
   * board's own padding/border frame.
   * @returns {number|null} applied cell size in px (null = not measurable)
   */
  fitToArea(areaEl) {
    if (!areaEl || typeof areaEl.getBoundingClientRect !== 'function') return null;
    const rect = areaEl.getBoundingClientRect();
    const cs = typeof getComputedStyle === 'function' ? getComputedStyle(areaEl) : null;
    const num = (v) => Number.isFinite(parseFloat(v)) ? parseFloat(v) : 0;
    const bcs = this.container.getBoundingClientRect ? getComputedStyle(this.container) : null;
    const extraX = bcs
      ? num(bcs.paddingLeft) + num(bcs.paddingRight) + num(bcs.borderLeftWidth) + num(bcs.borderRightWidth)
      : 0;
    const extraY = bcs
      ? num(bcs.paddingTop) + num(bcs.paddingBottom) + num(bcs.borderTopWidth) + num(bcs.borderBottomWidth)
      : 0;
    const availW = rect.width - (cs ? num(cs.paddingLeft) + num(cs.paddingRight) : 0) - extraX;
    const availH = rect.height - (cs ? num(cs.paddingTop) + num(cs.paddingBottom) : 0) - extraY;
    const size = computeCellSize(availW, availH, this.width, this.height);
    if (size !== null) this.setCellSize(size);
    return size;
  }

  /**
   * Fit once, then keep refitting while the area resizes (window resizes
   * propagate through the flex layout). Returns a disconnect function.
   * @param {HTMLElement} areaEl the element whose size bounds the board
   */
  observeArea(areaEl) {
    this._areaEl = areaEl;
    this.fitToArea(areaEl);
    if (typeof ResizeObserver === 'undefined') return () => {};
    this._resizeObserver = new ResizeObserver(() => this.fitToArea(this._areaEl));
    this._resizeObserver.observe(areaEl);
    return () => this.destroy();
  }

  /** Stop resize observation and drop the drag ghost (board is discarded). */
  destroy() {
    if (this._resizeObserver) {
      this._resizeObserver.disconnect();
      this._resizeObserver = null;
    }
    this._areaEl = null;
    this._hideGhost();
  }

  _computeDerived() {
    const { width, height, rooms, objects } = this.puzzle;
    this.playable = new Set();
    this.roomOfCell = new Map();
    this.roomCorners = new Map(); // room id -> "r,c"
    this.roomById = new Map(rooms.map((room) => [room.id, room]));
    for (const room of rooms) {
      for (const cell of room.cells) {
        const k = key(cell.r, cell.c);
        this.playable.add(k);
        this.roomOfCell.set(k, room.id);
        const corner = this.roomCorners.get(room.id);
        if (!corner || cell.r < corner.r || (cell.r === corner.r && cell.c < corner.c)) {
          this.roomCorners.set(room.id, cell);
        }
      }
    }
    this.objectAt = new Map(); // "r,c" -> object
    this.fullAt = new Set();
    for (const obj of objects) {
      const full = isFullType(obj.type);
      for (const cell of obj.cells) {
        const k = key(cell.r, cell.c);
        this.objectAt.set(k, obj);
        if (full) this.fullAt.add(k);
      }
    }
    this.width = width;
    this.height = height;
  }

  isPlayable(r, c) { return this.playable.has(key(r, c)); }
  isFullObject(r, c) { return this.fullAt.has(key(r, c)); }

  /** True when a person chip currently stands on (r, c). */
  isOccupied(r, c) {
    for (const pos of this.chipCell.values()) {
      if (pos.r === r && pos.c === c) return true;
    }
    return false;
  }

  /** Placement guard: void / full-object / occupied cells reject drops.
   *  (Whether the dragged person is already placed is main.js's concern.) */
  canDropAt(r, c) {
    return this.isPlayable(r, c) && !this.isFullObject(r, c) && !this.isOccupied(r, c);
  }

  cellEl(r, c) { return this.cellEls.get(key(r, c)) || null; }

  render() {
    this.container.innerHTML = '';
    this.cellEls.clear();
    this.chipByPerson.clear();
    this.chipCell.clear();
    this.container.style.gridTemplateColumns = `repeat(${this.width}, var(--cell))`;
    this.container.style.gridTemplateRows = `repeat(${this.height}, var(--cell))`;

    for (let r = 0; r < this.height; r++) {
      for (let c = 0; c < this.width; c++) {
        if (!this.isPlayable(r, c)) continue; // voids are not rendered
        const el = this._buildCell(r, c);
        this.container.appendChild(el);
        this.cellEls.set(key(r, c), el);
      }
    }
    this._renderObjects();
  }

  _buildCell(r, c) {
    const el = document.createElement('div');
    el.className = 'cell';
    el.dataset.r = String(r);
    el.dataset.c = String(c);
    el.style.gridRow = String(r + 1);
    el.style.gridColumn = String(c + 1);
    const roomId = this.roomOfCell.get(key(r, c));
    // Hue per room; saturation/lightness come from CSS (theme-dependent).
    setStyleVar(el, '--room-h', String(roomHue(roomId)));
    // Diagonal wave index for the entry animation (CSS keyframes).
    setStyleVar(el, '--step', String(r + c));
    this._applyWalls(el, r, c);

    const corner = this.roomCorners.get(roomId);
    if (corner && corner.r === r && corner.c === c) {
      const badge = document.createElement('span');
      badge.className = 'room-badge';
      // D1 clues name the room ("В спальне было…"), so the badge shows the
      // room NAME when the puzzle has one (ideas.md v2 names); the numeric
      // id remains the fallback for legacy puzzles.
      const room = this.roomById.get(roomId);
      badge.textContent = (room && room.name) || String(roomId);
      el.appendChild(badge);
    }

    if (!isFullType((this.objectAt.get(key(r, c)) || {}).type)) {
      el.addEventListener('click', () => {
        if (!this.locked) this.handlers.onCellClick && this.handlers.onCellClick(r, c);
      });
    }
    return el;
  }

  /** Thick walls: board edge / voids / different rooms; thin line inside a room. */
  _applyWalls(el, r, c) {
    const here = this.roomOfCell.get(key(r, c));
    const sides = [
      ['top', r - 1, c],
      ['left', r, c - 1],
      ['bottom', r + 1, c],
      ['right', r, c + 1],
    ];
    for (const [side, nr, nc] of sides) {
      const neighborRoom = this.roomOfCell.get(key(nr, nc));
      if (neighborRoom !== here) el.classList.add(`wall-${side}`);
    }
  }

  _renderObjects() {
    const rendered = new Set(); // object ids already consumed by a group
    for (const obj of this.puzzle.objects) {
      if (rendered.has(obj.id)) continue;
      const group = this._mergeGroup(obj);
      group.forEach((o) => rendered.add(o.id));
      this._renderObjectGroup(group);
    }
  }

  /** Connected component of same-type same-room mergeable instances. */
  _mergeGroup(obj) {
    if (!MERGEABLE.has(obj.type)) return [obj];
    const roomOf = (cell) => this.roomOfCell.get(key(cell.r, cell.c));
    const group = [obj];
    const seen = new Set([obj.id]);
    let grew = true;
    while (grew) {
      grew = false;
      for (const other of this.puzzle.objects) {
        if (seen.has(other.id) || other.type !== obj.type) continue;
        if (roomOf(other.cells[0]) !== roomOf(obj.cells[0])) continue;
        const touches = group.some((g) =>
          g.cells.some((a) => other.cells.some((b) => adjacent(a, b))));
        if (touches) {
          group.push(other);
          seen.add(other.id);
          grew = true;
        }
      }
    }
    return group;
  }

  _renderObjectGroup(group) {
    const cells = group.flatMap((o) => o.cells);
    const full = isFullType(group[0].type);
    const multi = group.length > 1 || cells.length > 1; // merged or bed

    if (!multi) {
      const host = this.cellEl(cells[0].r, cells[0].c);
      if (!host) return; // defensive: cell outside the grid
      const icon = this._buildIcon(group, multi, full);
      host.appendChild(icon);
      host.classList.add(full ? 'cell--full' : 'cell--partial');
      return;
    }

    // A merged union is rarely a rectangle: one big icon over the union
    // bounding box would visually cover the non-merged cells of L/T shapes,
    // so render one icon per rectangle of a decomposition of the actual
    // cell union instead (SPEC §2: merging is visual only).
    for (const rect of this._unionRectangles(cells)) {
      const icon = this._buildIcon(group, multi, full);
      icon.style.gridRow = `${rect.r + 1} / span ${rect.h}`;
      icon.style.gridColumn = `${rect.c + 1} / span ${rect.w}`;
      this.container.appendChild(icon);
    }
    if (full) {
      // covered cells still show the "no drop" hatch
      for (const cell of cells) {
        const host = this.cellEl(cell.r, cell.c);
        if (host) host.classList.add('cell--full');
      }
    }
  }

  /** One object icon element (class + inline SVG, no grid positioning). */
  _buildIcon(group, multi, full) {
    const icon = document.createElement('span');
    icon.className = 'obj' + (multi ? ' obj--multi' : '') + (full ? ' obj--full' : '');
    const markup = objectIcon(group[0].type);
    if (markup) icon.innerHTML = markup;
    else icon.textContent = '❓'; // unknown type: keep the old fallback glyph
    if (group.length > 1) icon.title = 'Объединённый объект';
    return icon;
  }

  /**
   * Greedy maximal-rectangle decomposition of the union of cells. Every
   * rectangle lies inside the union (a non-union cell is never covered):
   * repeatedly take the top-left-most remaining cell, extend the rectangle
   * right along its row as far as the union allows, then down while the
   * whole strip stays inside the union.
   */
  _unionRectangles(cells) {
    const remaining = new Set(cells.map(({ r, c }) => key(r, c)));
    const rects = [];
    while (remaining.size) {
      const [r0, c0] = [...remaining]
        .map((k) => k.split(',').map(Number))
        .sort((a, b) => a[0] - b[0] || a[1] - b[1])[0];
      let w = 1;
      while (remaining.has(key(r0, c0 + w))) w++;
      let h = 1;
      let grows = true;
      while (grows) {
        for (let c = c0; c < c0 + w; c++) {
          if (!remaining.has(key(r0 + h, c))) {
            grows = false;
            break;
          }
        }
        if (grows) h++;
      }
      for (let r = r0; r < r0 + h; r++) {
        for (let c = c0; c < c0 + w; c++) remaining.delete(key(r, c));
      }
      rects.push({ r: r0, c: c0, w, h });
    }
    return rects;
  }

  // --- people ---

  /**
   * Render a person chip inside a cell.
   * @param {object} person {id, name, portrait_seed}
   */
  placePerson(r, c, person) {
    const host = this.cellEl(r, c);
    if (!host || this.chipByPerson.has(person.id)) return;
    const chip = this._buildChip(person, true);
    chip.addEventListener('click', (e) => {
      e.stopPropagation();
      if (!this.locked) this.handlers.onPlacedClick && this.handlers.onPlacedClick(person.id);
    });
    host.appendChild(chip);
    this.chipByPerson.set(person.id, chip);
    this.chipCell.set(person.id, { r, c });
  }

  removePerson(personId) {
    const chip = this.chipByPerson.get(personId);
    if (chip) {
      chip.remove();
      this.chipByPerson.delete(personId);
      this.chipCell.delete(personId);
      chip.classList.remove('chip--misplaced');
    }
  }

  hasPerson(personId) { return this.chipByPerson.has(personId); }

  setMark(r, c, marked) {
    const host = this.cellEl(r, c);
    if (!host) return;
    let mark = host.querySelector('.mark');
    if (marked && !mark) {
      mark = document.createElement('span');
      mark.className = 'mark';
      mark.textContent = '✕';
      host.appendChild(mark);
    } else if (!marked && mark) {
      mark.remove();
    }
  }

  setMisplaced(personId, misplaced) {
    const chip = this.chipByPerson.get(personId);
    if (chip) chip.classList.toggle('chip--misplaced', Boolean(misplaced));
  }

  clearMisplaced() {
    for (const chip of this.chipByPerson.values()) {
      chip.classList.remove('chip--misplaced');
    }
  }

  /** Show the server solution (win state); locks interactions. */
  showSolution(solution) {
    this.locked = true;
    for (const chip of this.chipByPerson.values()) chip.remove();
    this.chipByPerson.clear();
    this.chipCell.clear();
    for (const [personId, rc] of Object.entries(solution)) {
      const [r, c] = rc;
      const person = this.puzzle.people.find((p) => p.id === personId);
      if (person) this.placePerson(r, c, person);
    }
  }

  setLocked(locked) { this.locked = Boolean(locked); }

  /** Build a palette chip (portrait + name) and make it a drag source. */
  makePaletteChip(person) {
    const chip = this._buildChip(person, true);
    chip.classList.add('chip--palette');
    this.attachDragSource(chip, person);
    return chip;
  }

  /** Attach Pointer Events drag source (a palette chip). */
  attachDragSource(el, person) {
    el.addEventListener('pointerdown', (e) => {
      if (this.locked || (e.button !== undefined && e.button !== 0)) return;
      if (this.handlers.canDrag && !this.handlers.canDrag(person.id)) return;
      e.preventDefault();
      let moved = false;
      const startX = e.clientX;
      const startY = e.clientY;
      try { el.setPointerCapture(e.pointerId); } catch { /* detached */ }

      const onMove = (ev) => {
        if (!moved && Math.hypot(ev.clientX - startX, ev.clientY - startY) < 4) return;
        moved = true;
        this._showGhost(person, ev.clientX, ev.clientY);
      };
      const finish = (ev, drop) => {
        el.removeEventListener('pointermove', onMove);
        el.removeEventListener('pointerup', onUp);
        el.removeEventListener('pointercancel', onCancel);
        this._hideGhost();
        if (drop && moved) {
          const target = document.elementFromPoint(ev.clientX, ev.clientY);
          const cell = target && target.closest ? target.closest('.cell') : null;
          if (cell) {
            this.handlers.onDrop && this.handlers.onDrop(
              person.id, Number(cell.dataset.r), Number(cell.dataset.c));
          }
        }
      };
      const onUp = (ev) => finish(ev, true);
      const onCancel = () => finish(null, false);
      el.addEventListener('pointermove', onMove);
      el.addEventListener('pointerup', onUp);
      el.addEventListener('pointercancel', onCancel);
    });
  }

  _showGhost(person, x, y) {
    if (!this.ghost) {
      this.ghost = this._buildChip(person, false);
      this.ghost.classList.add('drag-ghost');
      document.body.appendChild(this.ghost);
    }
    this.ghost.style.left = `${x}px`;
    this.ghost.style.top = `${y}px`;
  }

  _hideGhost() {
    if (this.ghost) {
      this.ghost.remove();
      this.ghost = null;
    }
  }

  _buildChip(person, withName) {
    const p = portraitOf(person);
    const chip = document.createElement('div');
    chip.className = 'chip' + (p.isVictim ? ' chip--victim' : '');
    chip.dataset.personId = person.id;
    chip.title = person.name;
    const circle = document.createElement('span');
    circle.className = 'chip__circle';
    const portrait = portraitSvg(person);
    if (portrait) {
      // composite suspect portrait; the pastel circle tints the background
      // (lightness per theme via --chip-lit in CSS)
      setStyleVar(circle, '--chip-h', String(p.hue));
      circle.innerHTML = portrait;
    } else {
      circle.style.background = p.bg;
      circle.style.color = p.fg;
      circle.textContent = p.initial;
    }
    chip.appendChild(circle);
    if (withName) {
      const label = document.createElement('span');
      label.className = 'chip__name';
      label.textContent = person.name;
      chip.appendChild(label);
    }
    return chip;
  }
}

function key(r, c) { return `${r},${c}`; }

function adjacent(a, b) {
  return Math.abs(a.r - b.r) + Math.abs(a.c - b.c) === 1;
}

function isFullType(type) {
  // Full classes per SPEC §2: table, tv, wardrobe, fridge.
  return type === 'table' || type === 'tv' || type === 'wardrobe' || type === 'fridge';
}
