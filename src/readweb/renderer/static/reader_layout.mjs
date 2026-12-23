export const FOCAL = 0.22;
const root = document.documentElement;
const splitterWidth = 6;
const splitRem = 60;
const remSize = () => parseFloat(getComputedStyle(root).fontSize);

export function focalY() {
  const bar = document.querySelector(".reader-bar").getBoundingClientRect().bottom;
  return bar + (innerHeight - bar) * FOCAL;
}

// Return a reusable correction against the original coordinate, including subpixel
// rounding. Re-sampling a different character on each pointermove accumulates drift.
function readingAnchor() {
  const article = document.querySelector(".reader-shell article");
  const rect = article.getBoundingClientRect();
  const x = rect.left + rect.width / 2, y = focalY();
  if (y < rect.top || y >= rect.bottom) return;
  const hit = document.elementFromPoint(x, y);
  let measure;
  if (!hit?.closest("img, .slice-placeholder, [data-slot]")) {
    const caret = document.caretPositionFromPoint?.(x, y);
    const range = caret ? document.createRange() : document.caretRangeFromPoint?.(x, y);
    if (caret) {
      range.setStart(caret.offsetNode, caret.offset);
      range.collapse(true);
    }
    if (range && article.contains(range.startContainer) && range.getBoundingClientRect().height) {
      measure = () => range.getBoundingClientRect().top;
    }
  }
  if (!measure) {
    const block = hit?.closest("img, .slice-placeholder, article > *");
    if (!block || !article.contains(block)) return;
    const before = block.getBoundingClientRect();
    const ratio = (y - before.top) / before.height;
    measure = () => {
      const after = block.getBoundingClientRect();
      return after.top + ratio * after.height;
    };
  }
  const beforeTop = measure();
  return () => window.scrollBy({ top: measure() - beforeTop, behavior: "instant" });
}

export function preserveReadingPosition(mutateLayout, anchor = readingAnchor()) {
  mutateLayout();
  anchor?.();
}

function read(key) {
  try { return localStorage.getItem(key); } catch { return null; }
}

function save(key, value) {
  try {
    if (value == null) localStorage.removeItem(key);
    else localStorage.setItem(key, String(value));
  } catch {}
}

export function createLayout(article) {
  const shell = article.closest(".reader-shell");
  const splitter = shell.querySelector("#compare-splitter");
  const toggle = document.querySelector("#compare-toggle");
  let compareOpen = read("readweb-compare-open") === "true";
  let compareRatio = Number(read("readweb-compare-ratio"));
  if (!(compareRatio > 0 && compareRatio < 1)) compareRatio = null;
  let dockOpen = read("readweb-rail-open") !== "false";
  let layout = "closed", compareWidth, canDock, toc, compare;
  let drag, frame;

  function dimensions() {
    const w = root.clientWidth, rem = remSize();
    return { w, rem, min: 22 * rem, max: w - 34 * rem - splitterWidth };
  }

  function update(anchor) {
    const { w, rem, min, max } = dimensions();
    const ratio = compareRatio ?? (w < 72 * rem ? 0.40 : 0.46);
    compareWidth = Math.max(min, Math.min(max, ratio * w));
    const split = layout === "dual" || layout === "triple";
    const wide = w >= (split ? splitRem - 1 : splitRem) * rem;
    const triple = layout === "triple";
    canDock = w >= (triple ? 95 : 96) * rem &&
      w - compareWidth - 15 * rem >= (triple ? 35 : 36) * rem;
    layout = !compareOpen ? "closed" : !wide ? "modal" : canDock && dockOpen ? "triple" : "dual";
    const state = { layout, railDocked: layout === "triple" };

    // The previous host may be display:none as soon as data-layout changes.
    const snapshot = drag?.snapshot ?? compare.snapshot();
    preserveReadingPosition(() => {
      shell.dataset.layout = layout;
      shell.style.setProperty("--compare-width", compareWidth + "px");
      if (root.hasAttribute("data-initial-layout")) {
        delete root.dataset.initialLayout;
        root.style.removeProperty("--compare-width");
      }
      toggle.setAttribute("aria-pressed", String(compareOpen));
      if (wide) {
        splitter.setAttribute("aria-valuenow", Math.round(100 * compareWidth / w));
        splitter.setAttribute("aria-valuemin", Math.round(100 * min / w));
        splitter.setAttribute("aria-valuemax", Math.round(100 * max / w));
      }
      toc.setLayout(state);
      compare.setLayout({ layout }, snapshot);
    }, anchor);
    state.railDocked = toc.docked;
    document.dispatchEvent(new CustomEvent("readweb:layout", { detail: state }));
  }

  function setCompareOpen(open) {
    if (compareOpen === open) return;
    compareOpen = open;
    save("readweb-compare-open", open);
    update();
  }

  function toggleDock() {
    dockOpen = !dockOpen;
    save("readweb-rail-open", dockOpen);
    update();
  }

  function resizeTo(width, anchor) {
    const { w, min, max } = dimensions();
    compareRatio = Math.min(max, Math.max(min, width)) / w;
    update(anchor);
  }

  function move() {
    frame = 0;
    resizeTo(drag.width + drag.start - drag.x, drag.anchor);
  }
  splitter.addEventListener("pointerdown", event => {
    if (drag || !event.isPrimary || event.button !== 0) return;
    splitter.setPointerCapture(event.pointerId);
    drag = {
      id: event.pointerId, width: compareWidth, start: event.clientX,
      anchor: readingAnchor() ?? null, snapshot: compare.snapshot(),
    };
  });
  splitter.addEventListener("pointermove", event => {
    if (event.pointerId !== drag?.id) return;
    drag.x = event.clientX;
    if (!frame) frame = requestAnimationFrame(move);
  });
  function finish(event) {
    if (event.pointerId !== drag?.id) return;
    if (frame) {
      cancelAnimationFrame(frame);
      move();
    }
    if (drag.x != null) save("readweb-compare-ratio", compareRatio);
    drag = null;
  }
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
    splitter.addEventListener(type, finish);
  }
  splitter.addEventListener("dblclick", () => {
    compareRatio = null;
    save("readweb-compare-ratio", null);
    update();
  });
  splitter.addEventListener("keydown", event => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    resizeTo(compareWidth + (event.key === "ArrowLeft" ? 1 : -1) * remSize());
    save("readweb-compare-ratio", compareRatio);
  });

  function start(rail, viewer) {
    toc = rail;
    compare = viewer;
    toggle.addEventListener("click", () => setCompareOpen(!compareOpen));
    addEventListener("resize", () => update(drag?.anchor));
    // A backdrop is outside the dialog's hit-test area. Only install blocking
    // listeners on the document while it is covered by a modal.
    for (const dialog of document.querySelectorAll(".rail-drawer, #original-dialog")) {
      function blockBackdrop(event) {
        if (event.target === dialog || event.target.closest?.(".pdf-toolbar")) event.preventDefault();
      }
      dialog.addEventListener("beforetoggle", event => {
        for (const type of ["wheel", "touchmove"]) {
          if (event.newState === "open") document.addEventListener(type, blockBackdrop, { passive: false });
          else document.removeEventListener(type, blockBackdrop);
        }
      });
    }
    update();
  }

  return {
    start, setCompareOpen, toggleDock,
    get dockOpen() { return dockOpen; },
    get canDock() { return canDock; },
    get canSplit() { return root.clientWidth >= splitRem * remSize(); },
    get layout() { return layout; },
  };
}
