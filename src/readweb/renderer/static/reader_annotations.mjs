import {
  anchors, EXCLUDED_SELECTOR, expandFormulae, serializeRange, TRANSLATION_SELECTOR,
} from "./reader_pages.mjs";
import { importAnnotations } from "./annotation_import.mjs";

const SLOT_WARNING = "选区包含未解析或无法结构化的页面，请待该页解析后分段划线";
const ATOM = "\ufffc";
const BLOCK = "article > [id][data-page]";
const effective = /[\p{L}\p{N}]/u;
const element = node => node.nodeType === 1 ? node : node.parentElement;
const blockOf = node => element(node)?.closest(BLOCK);
const slotsIn = article => [...article.querySelectorAll(".slice-placeholder")]
  .filter(slot => !slot.closest(TRANSLATION_SELECTOR));
const blocksIn = article => [...article.querySelectorAll(BLOCK)]
  .filter(block => !block.closest(EXCLUDED_SELECTOR));

// One unit per Unicode code point or complete formula. DOM offsets and JS
// indexOf are UTF-16, while page offsets and context lengths count code points.
function readBlock(block) {
  let page = Number(block.dataset.page);
  const units = [];
  function visit(node) {
    if (node.nodeType === 3) {
      let offset = 0;
      for (const text of node.data) {
        units.push({ block, page, node, offset, text });
        offset += text.length;
      }
    } else if (node.nodeType === 1) {
      if (node.matches(".page-marker")) page = Number(node.dataset.page);
      else if (node.matches(EXCLUDED_SELECTOR)) return;
      else if (node.matches(".math-inline,.eq-body")) {
        const source = node.querySelector(EXCLUDED_SELECTOR) ? node.cloneNode(true) : node;
        if (source !== node) source.querySelectorAll(EXCLUDED_SELECTOR).forEach(child => child.remove());
        units.push({ block, page, node, formula: true, text: source.textContent });
      } else {
        for (const child of node.childNodes) visit(child);
      }
    }
  }
  visit(block);
  return units;
}

function normalize(units, atomic) {
  const chars = [], sources = [], offsets = [];
  let space, dash;
  let joining = false;
  let length = 0;
  function emit(ch, index) {
    offsets.push(length);
    length += ch.length;
    chars.push(ch);
    sources.push(index);
  }
  function append(ch, i) {
    const last = chars.at(-1);
    if (space !== undefined && last && !(atomic && (last === ATOM || ch === ATOM)) &&
        !/[,.;:!?]/.test(ch)) emit(" ", space);
    space = undefined;
    emit(ch, i);
  }
  for (let i = 0; i < units.length; i++) {
    const u = units[i];
    for (const ch of atomic && u.formula ? ATOM : u.text) {
      if (/\s/u.test(ch)) {
        // Remove a line-break hyphen before folding the surrounding whitespace.
        if (dash !== undefined) joining = true;
        dash = undefined;
        if (!joining) space ??= i;
        continue;
      }
      joining = false;
      if (dash !== undefined) append("-", dash);
      dash = ch === "-" ? i : undefined;
      if (dash === undefined) append(ch, i);
    }
  }
  if (dash !== undefined) append("-", dash);
  return { chars, text: chars.join(""), sources, offsets };
}

function lowerBound(list, value) {
  let lo = 0, hi = list.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (list[mid] < value) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

function stream(units) {
  const a = normalize(units, true), b = normalize(units, false);
  const first = new Map(), byId = new Map();
  a.sources.forEach((source, i) => {
    const u = units[source];
    if (!first.has(u.page)) first.set(u.page, i);
    if (u.block && !byId.has(u.block.id)) byId.set(u.block.id, i);
  });
  return { units, a, b, first, byId, exact: a.text, exact_text: b.text };
}

function selected(unit, range) {
  if (!unit.node || !range.intersectsNode(unit.node)) return false;
  return unit.formula || (
    (range.startContainer !== unit.node || unit.offset >= range.startOffset) &&
    (range.endContainer !== unit.node || unit.offset < range.endOffset));
}

function selectionBounds(units, range) {
  const lo = units.findIndex(u => selected(u, range));
  const hi = units.findLastIndex(u => selected(u, range)) + 1;
  return [lo, hi];
}

export function extractNormalizedStream(range, rows) {
  if (!rows) {
    const root = element(range.commonAncestorContainer);
    const block = blockOf(root);
    const blocks = block ? [block] : blocksIn(root).filter(b => range.intersectsNode(b));
    rows = blocks.map(readBlock);
  }
  const units = joinRows(rows);
  const [lo, hi] = selectionBounds(units, range);
  return stream(lo < 0 ? [] : units.slice(lo, hi));
}

function joinRows(rows) {
  const units = [];
  for (const row of rows) {
    if (!row.length) continue;
    if (units.length) units.push({ page: row[0].page, text: " " });
    for (const unit of row) units.push(unit);
  }
  return units;
}

function contextScore(context, chars, index, step) {
  let score = 0;
  for (const ch of context) {
    if (chars[index] !== ch) break;
    if (effective.test(ch)) score++;
    index += step;
  }
  return score;
}

function candidates(item, w, mode, probe) {
  const layer = mode === "A" ? w.a : w.b;
  const needle = mode === "A" ? item.quote.exact : item.quote.exact_text;
  if (!needle) return [];
  const prefix = Array.from(item.quote.prefix || "").reverse().slice(0, 32);
  const suffix = Array.from(item.quote.suffix || "").slice(0, 32);
  const hits = [];
  const hint = item.target?.page_offset;
  function consider(pos) {
    const begin = lowerBound(layer.offsets, pos);
    const end = lowerBound(layer.offsets, pos + needle.length);
    const lo = layer.sources[begin], hi = layer.sources[end - 1] + 1;
    // Ignore a formula's collapsed outer whitespace, but never accept a
    // partial formula, even when its remaining symbols follow an inner space.
    const before = layer.chars[begin - 1] === " " ? begin - 2 : begin - 1;
    const after = layer.chars[end] === " " ? end + 1 : end;
    if (layer.sources[before] === lo || layer.sources[after] === hi - 1) return;
    const start = w.units[lo], finish = w.units[hi - 1];
    if (!start.node || !finish.node) return;
    const a = lowerBound(w.a.sources, lo), b = lowerBound(w.a.sources, hi);
    const left = contextScore(prefix, w.a.chars, a - 1, -1);
    const right = contextScore(suffix, w.a.chars, b, 1);
    const distance = hint != null && start.page === item.page_start
      ? Math.abs(a - w.first.get(start.page) - hint) : Infinity;
    hits.push({ start, finish, lo, hi, score: left + right, side: Math.max(left, right), distance, mode });
  }

  // Tier 0 can seed a candidate, never override ambiguity across the window.
  const index = mode === "A" || probe == null ? probe : lowerBound(w.b.sources, w.a.sources[probe]);
  const pos = layer.offsets[index];
  const fast = probe != null && pos != null && layer.text.startsWith(needle, pos);
  if (fast) consider(pos);
  for (let p = layer.text.indexOf(needle); p >= 0; p = layer.text.indexOf(needle, p + 1)) {
    if (!fast || p !== pos) consider(p);
  }
  return hits;
}

export function resolveQuote(item, w) {
  const first = w.first.get(item.page_start);
  const offset = item.target?.page_offset;
  const probe = first != null && offset != null ? first + offset : w.byId.get(item.target?.start_block_id);
  let hits = candidates(item, w, "A", probe);
  if (!hits.length) hits = candidates(item, w, "B", probe);
  if (!hits.length) return;
  const best = hits.reduce((n, hit) => Math.max(n, hit.score), 0);
  if (hits.length > 1 && !best) return;
  let top = hits.filter(hit => hit.score === best);
  if (top.length > 1) {
    const near = top.reduce((n, hit) => Math.min(n, hit.distance), Infinity);
    top = top.filter(hit => hit.distance === near && near <= 8);
    if (top.length !== 1) return;
  }
  const hit = top[0];
  if (Array.from(item.quote.exact).filter(ch => effective.test(ch)).length < 4 &&
      hit.side < 4 && !(hit.distance <= 8 && best > 0)) return;
  return hit;
}

function rangeFor({ start, finish }) {
  const range = start.node.ownerDocument.createRange();
  if (start.formula) range.setStartBefore(start.node);
  else range.setStart(start.node, start.offset);
  if (finish.formula) range.setEndAfter(finish.node);
  else range.setEnd(finish.node, finish.offset + finish.text.length);
  return range;
}

// A triple-click on the preceding paragraph may end at (slot, 0).
// Move that boundary out of the replaceable subtree on the cloned range.
function trimSlotEnd(range) {
  if (range.endOffset !== 0) return;
  const slot = element(range.endContainer)?.closest(".slice-placeholder");
  if (slot) range.setEndBefore(slot);
}

// Cache only the source units across batches. Derived windows are shared within
// a batch and discarded on any mutation so no stale offsets survive a splice.
export function createIndex(article) {
  const cache = new WeakMap();
  let rows, positions, slots, windows, pending, stale;
  function read(block) {
    if (!cache.has(block)) cache.set(block, readBlock(block));
    return cache.get(block);
  }
  function reset() {
    stale = false;
    windows = new Map();
    slots = slotsIn(article);
    pending = new Set(slots.filter(node => node.matches("section.slice-placeholder[data-slot]"))
      .flatMap(node => (node.dataset.pages || node.id.slice(5)).split(",").map(Number)));
    rows = blocksIn(article).map(block => {
      const page = Number(block.dataset.page);
      let end = page;
      for (const marker of block.querySelectorAll(".page-marker")) {
        if (!marker.closest(TRANSLATION_SELECTOR)) end = Number(marker.dataset.page);
      }
      return { block, page, end };
    });
    positions = new Map(rows.map(({ block }, i) => [block, i]));
  }
  function windowFor(lo, hi) {
    const key = lo + ":" + hi;
    if (!windows.has(key)) {
      if (windows.size >= 32) windows.delete(windows.keys().next().value);
      const group = rows.filter(row => row.page <= hi && row.end >= lo)
        .map(row => read(row.block).filter(u => u.page >= lo && u.page <= hi));
      windows.set(key, stream(joinRows(group)));
    }
    return windows.get(key);
  }
  function capture(original, color) {
    if (stale) reset();
    const range = expandFormulae(original);
    trimSlotEnd(range);
    if (!article.contains(range.commonAncestorContainer) || range.collapsed) return;
    if (slotsIn(article).some(slot => range.intersectsNode(slot))) {
      throw new Error(SLOT_WARNING);
    }
    const blocks = rows.filter(row => range.intersectsNode(row.block));
    const part = extractNormalizedStream(range, blocks.map(row => read(row.block)));
    const start = part.units[part.a.sources[0]], finish = part.units[part.a.sources.at(-1)];
    if (!start || !part.exact) return;
    const w = windowFor(start.page - 1, finish.page + 1);
    const a = lowerBound(w.a.sources, w.units.indexOf(start));
    const b = lowerBound(w.a.sources, w.units.indexOf(finish) + 1);
    return {
      chapter_slug: article.dataset.chapter, color, page_start: start.page, page_end: finish.page,
      target: { start_block_id: start.block.id, page_offset: a - w.first.get(start.page) },
      quote: {
        exact: part.exact, exact_text: part.exact_text || null,
        exact_latex: serializeRange(range, { latex: true }),
        prefix: w.a.chars.slice(Math.max(0, a - 32), a).join(""),
        suffix: w.a.chars.slice(b, b + 32).join(""),
      },
    };
  }
  function anchor(item, local) {
    if (stale) reset();
    const from = local?.from ?? item.page_start, to = local?.to ?? item.page_end;
    if (!local && [...pending].some(n => from <= n && n <= to)) return { state: "pending" };
    const w = local ? windowFor(from, to) : windowFor(from - 1, to + 1);
    const hit = resolveQuote(item, w);
    // A surviving source block must not silently lose its highlight to
    // another paragraph quoting the same words during an external rewrite.
    const sameBlock = (old, next) => !article.contains(old) || old === next;
    if (hit && (!local || (sameBlock(local.blocks[0], hit.start.block) &&
        sameBlock(local.blocks.at(-1), hit.finish.block)))) {
      const range = rangeFor(hit);
      if (!slots.some(slot => range.intersectsNode(slot))) {
        const units = w.units.slice(hit.lo, hit.hi);
        const blocks = [...new Set(units.map(u => u.block).filter(Boolean))];
        return {
          state: "active", range, blocks, mode: hit.mode, length: units.length,
          from: hit.start.page, to: hit.finish.page,
          formula: units.some(u => u.formula),
          pure: units.every(u => u.formula || !u.text.trim()),
        };
      }
    }
    return local ? { ...local, state: "suspended" } : { state: "orphan" };
  }
  function valid(item, entry) {
    if (stale) reset();
    const { range, mode } = entry;
    if (!range || range.collapsed || !article.contains(range.startContainer) ||
        !article.contains(range.endContainer)) return false;
    const key = mode === "A" ? "exact" : "exact_text";
    const first = positions.get(entry.blocks[0]);
    if (first == null || entry.blocks.some((block, i) =>
      positions.get(block) !== first + i || !range.intersectsNode(block))) return false;
    return extractNormalizedStream(range, entry.blocks.map(read))[key] === item.quote[key];
  }
  function invalidate(block) {
    stale = true;
    if (block) cache.delete(block);
  }
  invalidate();
  return { capture, anchor, valid, invalidate };
}

const $ = selector => document.querySelector(selector);
const colors = ["yellow", "green", "blue", "pink"];
const LAST_COLOR_KEY = "readweb-last-color";
function readLastColor() {
  try {
    const value = localStorage.getItem(LAST_COLOR_KEY);
    return colors.includes(value) ? value : "yellow";
  } catch { return "yellow"; }
}
function saveLastColor(color) {
  if (!colors.includes(color)) return;
  try { localStorage.setItem(LAST_COLOR_KEY, color); } catch {}
}
const translated = () => document.documentElement.matches(".translated-ltr,.translated-rtl");
const idle = callback => window.requestIdleCallback
  ? requestIdleCallback(callback, { timeout: 350 }) : setTimeout(callback, 0);

function painter(article, edit, toast) {
  const overlay = $("#note-overlay");
  const registry = typeof Highlight === "function" && CSS.highlights;
  const webkit = /AppleWebKit/.test(navigator.userAgent) &&
    (!/Chrome|Chromium|Edg\//.test(navigator.userAgent) || /iPhone|iPad/.test(navigator.userAgent));
  let index = new Map(), active = [], flashId, timer, frame, emphasis, fade;

  function draw() {
    frame = 0;
    const fragment = document.createDocumentFragment();
    const right = article.getBoundingClientRect().right + scrollX + 5;
    function add(kind, color, left, top, width, height) {
      const span = document.createElement("span");
      span.className = kind;
      span.dataset.color = color;
      span.style.left = left + "px";
      span.style.top = top + "px";
      if (width) span.style.width = width + "px";
      if (height) span.style.height = height + "px";
      fragment.append(span);
    }
    for (const { item, entry } of active) {
      const flash = item.id === flashId;
      const rectangles = !registry || (webkit && (entry.pure || (flash && entry.formula)));
      if (!rectangles && !item.note) continue;
      const rects = [...entry.range.getClientRects()].filter(r => r.width && r.height);
      if (item.note && rects.length) add("note-dot", item.color, right, scrollY + rects[0].top + 5);
      if (!rectangles) continue;
      // MathML supplies overlapping boxes for the parent and each child.
      const drawn = [];
      for (const r of rects) {
        if (drawn.some(d => d.left <= r.left && d.right >= r.right &&
            d.top <= r.top && d.bottom >= r.bottom)) continue;
        drawn.push(r);
        add("note-rect", flash ? "flash" : item.color, r.left + scrollX, r.top + scrollY, r.width, r.height);
      }
    }
    if (emphasis?.isConnected && !(registry && registry.has("rw-flash"))) {
      const r = emphasis.getBoundingClientRect();
      add("note-frame", "flash", r.left + scrollX, r.top + scrollY, r.width, r.height);
    }
    overlay.replaceChildren(fragment);
  }
  function scheduleDraw() {
    if (!frame) frame = requestAnimationFrame(draw);
  }
  const resize = new ResizeObserver(scheduleDraw);
  for (const node of [article, $(".reader-shell"), document.body]) resize.observe(node);
  article.addEventListener("scroll", scheduleDraw, true);
  document.addEventListener("readweb:layout", scheduleDraw);
  document.addEventListener("readweb:unlocked", scheduleDraw);
  document.addEventListener("readweb:emphasize", ({ detail: { block, notice } }) => {
    if (notice) toast(notice);
    let range;
    if (!block.matches("figure,table,.equation,.slice-placeholder,img") && block.textContent.trim()) {
      range = document.createRange();
      range.selectNodeContents(block);
      const children = block.querySelector(":scope > ul,:scope > ol");
      if (children) range.setEndBefore(children);
    }
    flash(undefined, range, block);
  });

  function update(items, entries) {
    active = [];
    index = new Map();
    const groups = new Map(colors.map(color => [color, []]));
    for (const [id, entry] of entries) {
      if (entry.state !== "active") continue;
      const item = items.get(id);
      groups.get(item.color).push(entry.range);
      active.push({ item, entry });
      for (const block of entry.blocks) {
        if (!index.has(block)) index.set(block, []);
        index.get(block).push({ item, entry });
      }
    }
    if (registry) {
      for (const [color, ranges] of groups) {
        if (ranges.length) registry.set("rw-" + color, new Highlight(...ranges));
        else registry.delete("rw-" + color);
      }
      const target = entries.get(flashId);
      if (target?.state === "active") registry.set("rw-flash", new Highlight(target.range));
      else if (!emphasis) registry.delete("rw-flash");
    }
    if (!active.length && !emphasis) overlay.replaceChildren();
    scheduleDraw();
  }

  function flash(id, range, block) {
    clearTimeout(timer);
    flashId = id;
    emphasis = block;
    if (registry) {
      if (range) registry.set("rw-flash", new Highlight(range));
      else registry.delete("rw-flash");
    }
    // Highlight pseudo-elements inherit the registered color from the root.
    fade?.cancel();
    fade = document.documentElement.animate([
      { "--rw-flash": "rgba(245,155,48,0.55)" },
      { "--rw-flash": "rgba(245,155,48,0)" },
    ], { duration: 1800, easing: "ease-in", fill: "forwards" });
    scheduleDraw();
    timer = setTimeout(() => {
      flashId = emphasis = undefined;
      fade.cancel();
      if (registry) registry.delete("rw-flash");
      scheduleDraw();
    }, 1800);
  }

  let clickTimer;
  article.addEventListener("dblclick", () => clearTimeout(clickTimer));
  article.addEventListener("click", event => {
    clearTimeout(clickTimer);
    if (event.altKey || event.detail !== 1 || event.target.closest("a,button,[data-source]," + EXCLUDED_SELECTOR)) return;
    const block = blockOf(event.target);
    if (!index.has(block)) return;
    const x = event.clientX, y = event.clientY;
    clickTimer = setTimeout(() => {
      if (!getSelection().isCollapsed || translated()) return;
      const caret = document.caretPositionFromPoint?.(x, y);
      const fallback = !caret && document.caretRangeFromPoint?.(x, y);
      const node = caret?.offsetNode ?? fallback?.startContainer;
      const offset = caret?.offset ?? fallback?.startOffset;
      if (!node || !article.contains(node)) return;
      let hit;
      for (const { item, entry } of index.get(block) || []) {
        if (hit && hit.length <= entry.length) continue;
        if (!entry.range.isPointInRange(node, offset)) continue;
        const line = [...entry.range.getClientRects()].find(r =>
          x >= r.left && x <= r.right && y >= r.top && y <= r.bottom);
        if (line) hit = { id: item.id, length: entry.length, line };
      }
      if (hit) edit(hit.id, { top: hit.line.top, bottom: hit.line.bottom, left: x, right: x });
    }, 250);
  });
  return { update, flash };
}

function showAt(popover, rect) {
  if (!popover.matches(":popover-open")) popover.showPopover();
  const { width, height } = popover.getBoundingClientRect();
  const touch = matchMedia("(pointer: coarse)").matches;
  const x = rect ? Math.min(rect.left, rect.right - width) : (innerWidth - width) / 2;
  const below = touch || (popover.id === "note-editor" && rect && rect.top - height - 10 < 8);
  const y = rect ? (below ? rect.bottom + 10 : rect.top - height - 10) : (innerHeight - height) / 2;
  popover.style.left = Math.max(8, Math.min(x, innerWidth - width - 8)) + "px";
  popover.style.top = Math.max(8, Math.min(y, innerHeight - height - 8)) + "px";
}

function setSource(button, doc, page, entry) {
  button.dataset.source = "/assets/" + doc + "/pages/" + (entry?.page ?? page);
  if (entry?.bbox) button.dataset.bbox = entry.bbox.join(",");
  else delete button.dataset.bbox;
}

function selectionTools(article, index, create, toast, compare) {
  const tools = $("#note-tools");
  const source = tools.querySelector(".note-source");
  let timer, snapshot, crossedSlot, readOnly;
  let dragging = false, pending = false;
  function clearSnapshot() {
    snapshot = undefined;
    crossedSlot = false;
  }
  function hide() {
    clearSnapshot();
    if (tools.matches(":popover-open")) tools.hidePopover();
  }
  function sync() {
    const selection = getSelection();
    if (!selection.rangeCount || selection.isCollapsed) return hide();
    snapshot = selection.getRangeAt(0).cloneRange();
    const root = snapshot.commonAncestorContainer;
    if (!article.contains(root)) return hide();
    const entry = compare.selection(snapshot);
    const excluded = element(root)?.closest(EXCLUDED_SELECTOR);
    readOnly = translated() || !!excluded;
    if (excluded && !excluded.matches(TRANSLATION_SELECTOR)) return hide();
    if (readOnly && !entry) return hide();
    source.hidden = !entry;
    if (entry) setSource(source, article.dataset.doc, entry.page, entry);
    for (const action of tools.querySelectorAll("[data-color],#add-note")) action.hidden = readOnly;
    trimSlotEnd(snapshot);
    if (snapshot.collapsed) return hide();
    // A cloned Range is still live. Remember any unsafe intersection even
    // if SSE removes the slot between selectionchange and the button click.
    crossedSlot = slotsIn(article).some(slot => snapshot.intersectsNode(slot));
    const rect = snapshot.getBoundingClientRect();
    if (!rect.height) return hide();
    showAt(tools, rect);
  }
  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(sync, 120);
  }
  tools.addEventListener("beforetoggle", event => {
    if (event.newState === "closed") clearSnapshot();
  });
  document.addEventListener("pointerdown", event => {
    if (!event.isPrimary || (event.pointerType !== "touch" && event.button !== 0)) return;
    if (tools.contains(event.target)) return;
    dragging = true;
    pending = false;
    clearTimeout(timer);
    hide();
  }, { capture: true });
  function endDrag(event) {
    if (event.type !== "blur" && !event.isPrimary) return;
    if (!dragging) return;
    dragging = false;
    if (pending) {
      pending = false;
      schedule();
    }
  }
  for (const type of ["pointerup", "pointercancel"]) {
    addEventListener(type, endDrag, { capture: true });
  }
  addEventListener("blur", endDrag);
  document.addEventListener("selectionchange", () => {
    if (dragging) {
      pending = true;
      clearTimeout(timer);
      return;
    }
    schedule();
  });
  tools.addEventListener("mousedown", event => event.preventDefault());
  tools.addEventListener("click", async event => {
    const button = event.target.closest("button");
    if (button === source) return hide();
    if (!button?.matches("[data-color],#add-note") || !snapshot || readOnly || translated()) return;
    const range = snapshot, unsafe = crossedSlot;
    hide();
    try {
      if (unsafe) throw new Error(SLOT_WARNING);
      const chosen = button.dataset.color || readLastColor();
      if (button.dataset.color) saveLastColor(chosen);
      const payload = index.capture(range, chosen);
      if (!payload) return;
      const rect = range.getBoundingClientRect();
      getSelection().removeAllRanges();
      await create(payload, button.id === "add-note", rect);
    } catch (error) { toast(error.message); }
  });
}

function editor(items, write, toast, sourceFor) {
  const card = $("#note-editor");
  const textarea = card.querySelector("textarea");
  const status = card.querySelector("output");
  const confirmBar = card.querySelector("#note-delete-bar");
  const deleteBtn = card.querySelector("#delete-note");
  let draft, timer;

  function setConfirming(show) {
    if (confirmBar) confirmBar.hidden = !show;
    if (deleteBtn) deleteBtn.setAttribute("aria-expanded", String(show));
  }
  function render() {
    card.dataset.color = draft.color;
    for (const button of card.querySelectorAll("[data-color]")) {
      button.setAttribute("aria-pressed", String(button.dataset.color === draft.color));
    }
  }
  function dirty(d) {
    return d.note !== d.base.note || d.color !== d.base.color;
  }
  async function save(d, explicit = false) {
    if (!d || d.deleting || !dirty(d) || (d.blocked && !explicit)) return;
    if (d.saving) {
      d.again = true;
      return;
    }
    if (d.blocked && d.latest) {
      if (!confirm("其他标签页已修改这条批注。用当前草稿覆盖最新版本？\n" + d.latest.note)) return;
      d.base = d.latest;
    }
    d.saving = true;
    d.blocked = false;
    const patch = { expected_rev: d.base.rev, note: d.note, color: d.color };
    try {
      d.base = await write("PATCH", d.base.id, patch);
      if (d === draft) status.textContent = dirty(d) ? "尚未保存" : "已保存";
    } catch (error) {
      d.blocked = true;
      d.latest = error.current;
      const message = error.current ? "版本冲突，草稿保留。点保存确认覆盖。" : error.message;
      if (d === draft) {
        status.textContent = message;
        if (!card.matches(":popover-open")) showAt(card);
      }
      toast(message);
    } finally {
      d.saving = false;
      if (d.again) {
        d.again = false;
        save(d);
      }
    }
  }

  textarea.oninput = () => {
    draft.note = textarea.value;
    clearTimeout(timer);
    if (!draft.blocked) {
      status.textContent = "尚未保存";
      timer = setTimeout(save, 850, draft);
    }
  };
  textarea.onkeydown = e => {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
      e.preventDefault();
      save(draft, true);
    }
  };
  card.addEventListener("beforetoggle", event => {
    if (event.newState === "closed") {
      clearTimeout(timer);
      setConfirming(false);
      save(draft);
    }
  });
  async function performDelete(d) {
    if (!d || d.saving || d.deleting) return;
    d.deleting = true;
    const snapshot = {
      chapter_slug: d.base.chapter_slug,
      color: d.base.color,
      page_start: d.base.page_start,
      page_end: d.base.page_end,
      target: d.base.target,
      quote: d.base.quote,
      note: d.base.note || "",
    };
    const isPureHighlight = !snapshot.note.trim();
    try {
      await write("DELETE", d.base.id);
      if (d === draft) {
        draft = undefined;
        setConfirming(false);
        card.hidePopover();
      }
      if (isPureHighlight) {
        toast("已删除高亮", {
          label: "撤销",
          duration: 5000,
          onClick: async () => {
            try {
              await write("POST", null, snapshot);
              toast("已恢复高亮");
            } catch (error) { toast(error.message); }
          },
        });
      }
    } catch (error) {
      d.deleting = false;
      toast(error.message);
    }
  }
  card.onclick = async event => {
    const button = event.target.closest("button");
    if (!button || !draft) return;
    if (button.dataset.color) {
      draft.color = button.dataset.color;
      saveLastColor(draft.color);
      render();
      save(draft);
    }
    if (button.id === "close-note") card.hidePopover();
    if (button.id === "save-note") save(draft, true);
    if (button.id === "note-delete-cancel") setConfirming(false);
    if (button.id === "note-delete-confirm") performDelete(draft);
    if (button.id === "delete-note" && !draft.saving && !draft.deleting) {
      const hasNote = !!(draft.note?.trim() || draft.base.note?.trim());
      if (hasNote && confirmBar) setConfirming(true);
      else performDelete(draft);
    }
  };
  addEventListener("pagehide", () => save(draft));
  return (id, rect) => {
    const item = items.get(id);
    if (!item) return;
    if (draft?.saving) return toast("正在保存，请稍候");
    if (draft?.blocked && dirty(draft)) {
      if (draft.base.id === id || !confirm("放弃未保存的草稿？")) return showAt(card);
    }
    clearTimeout(timer);
    setConfirming(false);
    draft = { base: item, color: item.color, note: item.note };
    card.querySelector("blockquote").textContent = item.quote.exact_latex;
    sourceFor(card.querySelector(".note-source"), item);
    textarea.value = item.note;
    status.textContent = "";
    render();
    showAt(card, rect);
    textarea.focus({ preventScroll: true });
  };
}

function notesPanel(article, items, entries, edit, navigate, reload, sourceFor) {
  const { doc, chapter } = article.dataset;
  const panel = $("#notes-panel");
  const filters = $("#note-filters");
  const emptyState = $("#note-empty");
  const search = $("#note-search"), color = $("#note-color"), only = $("#only-notes");
  const chapters = JSON.parse(panel.querySelector("[data-chapters]").dataset.chapters);
  const order = new Map(chapters.map((slug, index) => [slug, index]));
  const states = { suspended: "暂时隐藏", orphan: "未能定位", pending: "待解析" };
  let book = false;
  function urls() {
    const params = new URLSearchParams({ include_links: $("#note-links").checked });
    if (!book) params.set("chapter", chapter);
    const base = "/api/docs/" + doc + "/annotations/export?" + params + "&format=";
    $("#download-md").href = base + "markdown";
    $("#download-json").href = base + "json";
  }
  function sorted(rows) {
    // Establish a total order first, then fill the active positions in DOM order.
    // Comparing a mix of resolved and stale hints pairwise can be non-transitive.
    rows.sort((a, b) => (order.get(a.chapter_slug) ?? order.size) - (order.get(b.chapter_slug) ?? order.size) ||
      a.page_start - b.page_start ||
      Number(a.target?.page_offset == null) - Number(b.target?.page_offset == null) ||
      (a.target?.page_offset ?? 0) - (b.target?.page_offset ?? 0));
    const active = item => entries.get(item.id)?.state === "active";
    const resolved = rows.filter(active).sort((a, b) =>
      entries.get(a.id).range.compareBoundaryPoints(Range.START_TO_START, entries.get(b.id).range));
    let i = 0;
    return rows.map(row => active(row) ? resolved[i++] : row);
  }
  function render() {
    if (panel.hidden) return;
    const query = search.value.trim().toLocaleLowerCase();
    const scoped = [...items.values()].filter(item => book || item.chapter_slug === chapter);
    const showFilters = scoped.length > 8 || Boolean(query || color.value || only.checked);
    if (filters) filters.hidden = !showFilters;
    if (emptyState) emptyState.hidden = scoped.length > 0;
    const rows = scoped.filter(item =>
      (!color.value || item.color === color.value) &&
      (!only.checked || item.note.trim()) &&
      (item.quote.exact_latex + "\n" + item.note).toLocaleLowerCase().includes(query));
    const fragment = document.createDocumentFragment();
    for (const item of sorted(rows)) {
      const li = document.createElement("li");
      li.className = "note-card";
      const link = document.createElement("a");
      const state = entries.get(item.id)?.state;
      li.dataset.id = item.id;
      li.dataset.state = state || "other";
      li.dataset.color = item.color;
      const label = document.createElement("small");
      const aside = states[state];
      label.textContent = "第 " + item.page_start + " 页" + (aside ? " · " + aside : "");
      link.href = "/read/" + doc + "/" + encodeURIComponent(item.chapter_slug) + "#ann-" + item.id;
      link.append(label, document.createTextNode(item.quote.exact_latex));
      if (item.note) {
        const note = document.createElement("strong");
        note.textContent = item.note;
        link.append(note);
      }
      if (item.chapter_slug === chapter) {
        link.onclick = event => {
          if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          $(".rail-drawer[open]")?.close();
          history.pushState(null, "", link.hash);
          navigate();
        };
      }
      li.append(link);
      const actions = document.createElement("div");
      actions.className = "note-card-actions";
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn-ghost btn-sm";
      button.textContent = "编辑";
      button.onclick = () => { $(".rail-drawer[open]")?.close(); edit(item.id); };
      actions.append(button);
      const check = document.createElement("button");
      check.type = "button";
      check.className = "btn-ghost btn-sm";
      sourceFor(check, item);
      check.textContent = "原页";
      check.onclick = () => { $(".rail-drawer[open]")?.close(); };
      actions.append(check);
      li.append(actions);
      li.addEventListener("click", (event) => {
        if (event.target.closest("a, button")) return;
        link.click();
      });
      fragment.append(li);
    }
    const countEl = $("#note-count");
    countEl.hidden = scoped.length === 0;
    countEl.textContent = rows.length ? rows.length + " 条高亮/笔记" :
      scoped.length ? "没有匹配的高亮或笔记" : "";
    $("#note-list").replaceChildren(fragment);
  }
  const scopes = panel.querySelectorAll("[data-scope]");
  for (const button of scopes) button.onclick = () => {
    book = button.dataset.scope === "book";
    for (const other of scopes) other.setAttribute("aria-pressed", String(other === button));
    urls();
    render();
  };
  for (const field of [search, color, only]) field.oninput = render;
  $("#notes-tab").addEventListener("click", render);
  $("#note-links").onchange = urls;
  const status = $("#file-status");
  $("#copy-notes").onclick = async () => {
    try {
      const response = await fetch($("#download-md").href);
      if (!response.ok) throw new Error();
      await navigator.clipboard.writeText(await response.text());
      status.textContent = "已复制 Markdown";
    } catch { status.textContent = "复制失败，请下载 Markdown"; }
  };
  $("#import-notes").onchange = async event => {
    try {
      status.textContent = await importAnnotations(doc, event.target.files[0]) || "";
      if (status.textContent) reload();
    } catch (error) { status.textContent = error.message; }
    finally { event.target.value = ""; }
  };
  urls();
  return render;
}

export function startAnnotations(article, compare) {
  const { doc, chapter } = article.dataset;
  const url = "/api/docs/" + doc + "/annotations";
  const channel = new BroadcastChannel("readweb-ann:" + doc);
  const items = new Map(), entries = new Map();
  const index = createIndex(article);
  let toastTimer, pendingFocus, expectedY = scrollY, etag, generation = 0;
  let initial = true, initialCancelled = false, frozen = translated();
  function sourceFor(button, item) {
    const entry = entries.get(item.id);
    setSource(button, doc, item.page_start, entry?.state === "active" && compare.selection(entry.range));
  }
  const edit = editor(items, write, toast, sourceFor);
  const paint = painter(article, edit, toast);
  const render = notesPanel(article, items, entries, edit, navigate, reload, sourceFor);

  function toast(text, action) {
    clearTimeout(toastTimer);
    const node = $("#note-toast");
    if (action?.label && action?.onClick) {
      const span = document.createElement("span");
      span.textContent = text;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn-ghost btn-sm";
      btn.textContent = action.label;
      btn.onclick = () => {
        clearTimeout(toastTimer);
        node.hidden = true;
        action.onClick();
      };
      node.replaceChildren(span, btn);
    } else {
      node.textContent = text;
    }
    node.hidden = false;
    toastTimer = setTimeout(() => { node.hidden = true; }, action?.duration ?? 3500);
  }
  function update() {
    paint.update(items, entries);
    render();
  }
  function locate(item) {
    if (item.chapter_slug !== chapter) entries.delete(item.id);
    else entries.set(item.id, frozen ? { state: "suspended" } : index.anchor(item));
  }

  function focus(id) {
    const entry = entries.get(id);
    if (!entry) return;
    pendingFocus = undefined;
    if (entry.state === "active") {
      const rect = entry.range.getBoundingClientRect();
      scrollBy({ top: rect.top - innerHeight * 0.35, behavior: "instant" });
      paint.flash(id, entry.range);
    } else {
      anchors(article).get(items.get(id).page_start)?.scrollIntoView({ block: "start", behavior: "instant" });
      if (entry.state === "pending") {
        expectedY = scrollY;
        pendingFocus = id;
      } else if (entry.state === "suspended") {
        toast("页面处于翻译或改写状态，已跳至原页");
      } else toast("无法定位原文，已跳至原页");
    }
  }
  function navigate() {
    pendingFocus = undefined;
    const id = location.hash.match(/^#ann-(ann_[a-f0-9]{12})$/)?.[1];
    if (items.has(id)) focus(id);
  }
  function cancelFocus(event) {
    if (event?.target.closest?.("#pdf-compare, #original-dialog")) return;
    if (initial) initialCancelled = true;
    pendingFocus = undefined;
  }
  addEventListener("hashchange", navigate);
  for (const event of ["wheel", "touchmove"]) addEventListener(event, cancelFocus, { passive: true });
  addEventListener("scroll", () => {
    if ((initial || pendingFocus) && Math.abs(scrollY - expectedY) > 1) cancelFocus();
  }, { passive: true });

  function report(reason, start, count) {
    document.dispatchEvent(new CustomEvent("readweb:anchored", {
      detail: { reason, count, ms: performance.now() - start },
    }));
  }
  async function reload() {
    const version = ++generation;
    try {
      const response = await fetch(url, { headers: etag ? { "If-None-Match": etag } : {} });
      if (response.status === 304) return;
      if (!response.ok) throw new Error();
      const result = await response.json();
      if (version !== generation) return;
      etag = response.headers.get("ETag");
      const start = performance.now();
      const incoming = new Map((result.annotations || []).map(item => [item.id, item]));
      for (const id of items.keys()) {
        if (!incoming.has(id)) { entries.delete(id); items.delete(id); }
      }
      let count = 0;
      for (const [id, item] of [...incoming].sort((a, b) => a[1].page_start - b[1].page_start)) {
        const old = items.get(id);
        items.set(id, item);
        // A note or color edit in a second tab does not invalidate the anchor.
        // In particular it must not turn a temporarily suspended range into an orphan.
        if (!old || old.chapter_slug !== item.chapter_slug || old.page_start !== item.page_start ||
            old.page_end !== item.page_end || JSON.stringify(old.quote) !== JSON.stringify(item.quote) ||
            JSON.stringify(old.target) !== JSON.stringify(item.target)) {
          locate(item);
          if (item.chapter_slug === chapter) count++;
        }
      }
      update();
      report(initial ? "initial" : "refresh", start, count);
      if (initial) {
        initial = false;
        if (!initialCancelled) navigate();
      }
    } catch { toast("无法加载批注，请刷新重试"); }
  }

  async function write(method, id, data) {
    const body = data && JSON.stringify(data);
    const response = await fetch(url + (id ? "/" + id : ""), {
      method, body, headers: { "Content-Type": "application/json" },
      keepalive: method === "PATCH" && new Blob([body]).size < 64000,
    });
    const result = await response.json();
    if (!response.ok) {
      if (response.status === 409) reload();
      throw Object.assign(new Error(typeof result.detail === "string" ? result.detail : "批注保存失败"),
        { current: result.detail?.current });
    }
    generation++;
    if (method === "DELETE") {
      entries.delete(id);
      items.delete(id);
    } else {
      items.set(result.id, result);
      if (!entries.has(result.id)) locate(result);
    }
    update();
    channel.postMessage("refresh");
    // Reconcile a GET superseded by this write and concurrent remote writes.
    reload();
    return result;
  }
  selectionTools(article, index, async (data, withNote, rect) => {
    const item = await write("POST", null, data);
    if (withNote) edit(item.id, rect);
    else if (entries.get(item.id)?.state === "orphan") toast("摘录已保存，上下文不足以安全定位");
  }, toast, compare);
  channel.onmessage = reload;
  document.addEventListener("visibilitychange", () => { if (!document.hidden) reload(); });

  document.addEventListener("readweb:unlocked", event => {
    const pages = event.detail.pages;
    // reader.js has already compensated the viewport at this point.
    if (initial || pendingFocus) expectedY = scrollY;
    index.invalidate();
    idle(() => {
      if (frozen) return;
      const start = performance.now();
      let count = 0;
      for (const [id, entry] of entries) {
        if (entry.state !== "pending" && entry.state !== "orphan") continue;
        const item = items.get(id);
        const pad = entry.state === "orphan" ? 1 : 0;
        if (!pages.some(p => p >= item.page_start - pad && p <= item.page_end + pad)) continue;
        locate(item);
        count++;
      }
      update();
      report("unlock", start, count);
      if (pendingFocus && entries.get(pendingFocus)?.state !== "pending") focus(pendingFocus);
    });
  });

  function validate(id, entry) {
    const item = items.get(id);
    if (!entry.range) {
      // A tab may have loaded while already translated. Removing the root
      // class can precede restoration of the original text by several turns.
      const next = index.anchor(item);
      if (entry.state !== "suspended" || next.state !== "orphan") entries.set(id, next);
    } else if (index.valid(item, entry)) entry.state = "active";
    else entries.set(id, index.anchor(item, entry));
  }
  new MutationObserver(() => {
    if (frozen === translated()) return;
    frozen = translated();
    if (frozen) {
      for (const entry of entries.values()) {
        if (entry.state === "active") entry.state = "suspended";
      }
      update();
      return;
    }
    // Let the article observer invalidate any text restored in the same turn.
    queueMicrotask(() => {
      if (frozen) return;
      for (const [id, entry] of entries) {
        if (entry.state === "suspended" || entry.state === "pending") validate(id, entry);
      }
      update();
      if (pendingFocus && entries.get(pendingFocus)?.state === "active") focus(pendingFocus);
    });
  }).observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });

  const changed = new Set();
  let scheduled = false;
  new MutationObserver(records => {
    for (const record of records) {
      const block = blockOf(record.target);
      if (block) changed.add(block);
      for (const node of [...record.removedNodes, ...record.addedNodes]) {
        if (node.nodeType === 1 && node.matches("[id][data-page]")) changed.add(node);
      }
    }
    index.invalidate();
    for (const block of changed) index.invalidate(block);
    if (scheduled) return;
    scheduled = true;
    idle(() => {
      scheduled = false;
      if (!frozen) {
        let touched = false;
        for (const [id, entry] of entries) {
          if (entry.state === "suspended" ||
              (entry.state === "active" && entry.blocks.some(b => changed.has(b)))) {
            validate(id, entry);
            touched = true;
          }
        }
        if (touched) update();
      }
      changed.clear();
    });
  }).observe(article, { childList: true, characterData: true, subtree: true });
  reload();
}
