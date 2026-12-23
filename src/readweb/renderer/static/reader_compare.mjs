import { focalY } from "./reader_layout.mjs";
import { anchors, EXCLUDED_SELECTOR, originalBlock, TRANSLATION_SELECTOR, viewportPage } from "./reader_pages.mjs";

const clamp = (n, min, max) => Math.max(min, Math.min(n, max));

const BLOCK = "article > [id][data-page]";
const translated = () => document.documentElement.matches(".translated-ltr,.translated-rtl");
const box = value => value?.split(",").map(Number);
const containsY = (rect, y) => rect.top <= y && y < rect.bottom;

// Source order within a page is not spatial order (especially for columns).
function nearest(entries, x, y) {
  let best, distance = Infinity, area = Infinity;
  for (const entry of entries ?? []) {
    const [l, t, r, b] = entry.bbox;
    const d = Math.hypot(x - clamp(x, l, r), y - clamp(y, t, b));
    const size = (r - l) * (b - t);
    if (d <= 0.03 + Number.EPSILON && (d < distance || (d === distance && size < area))) {
      best = entry;
      distance = d;
      area = size;
    }
  }
  return best;
}

function spatialIndex(article) {
  const pages = new Map(), byBlock = new Map(), slots = new Map();
  const markers = anchors(article);
  function add(block, page, bbox, marker) {
    const entry = { block, page, bbox, marker };
    if (!byBlock.has(block)) byBlock.set(block, []);
    byBlock.get(block).push(entry);
    if (!bbox) return;
    if (!pages.has(page)) pages.set(page, []);
    pages.get(page).push(entry);
  }
  for (const block of article.querySelectorAll(BLOCK)) {
    if (block.closest(EXCLUDED_SELECTOR)) continue;
    const page = Number(block.dataset.page);
    if (block.matches("ul,ol")) {
      const items = [...block.querySelectorAll("li[data-bbox]")].filter(li => !li.closest(EXCLUDED_SELECTOR));
      for (const item of items) add(item, page, box(item.dataset.bbox));
      if (items.length) continue;
    }
    add(block, page, box(block.dataset.bbox));
    if (block.matches("p")) {
      for (const marker of block.querySelectorAll(".page-marker[data-next-bbox]")) {
        if (!marker.closest(TRANSLATION_SELECTOR)) {
          add(block, Number(marker.dataset.page), box(marker.dataset.nextBbox), marker);
        }
      }
    }
  }
  for (const slot of article.querySelectorAll("article > section[data-slot]")) {
    if (slot.closest(TRANSLATION_SELECTOR) || slot.dataset.slot.endsWith(":full")) continue;
    for (const page of slot.dataset.pages.split(",").map(Number)) {
      if (!slots.has(page)) slots.set(page, []);
      slots.get(page).push(slot);
    }
  }

  function atPoint(node, y, range) {
    const el = node.nodeType === 1 ? node : node.parentElement;
    const owner = el?.closest(BLOCK);
    if (!owner) return;
    const block = owner.closest(TRANSLATION_SELECTOR) ? originalBlock(article, owner.id) : owner;
    let item = el.closest("li[data-bbox]");
    if (item && !byBlock.has(item) && block?.matches("ol,ul")) {
      // An extension can duplicate a list with all of its data attributes.
      const bbox = item.dataset.bbox;
      item = [...block.querySelectorAll("li[data-bbox]")].find(li =>
        byBlock.has(li) && li.dataset.bbox === bbox);
    }
    const entries = byBlock.get(item) ?? byBlock.get(block);
    if (!entries) return;
    // For a selection, DOM order disambiguates both sides of a marker on
    // the same line. Whole-page translation may reorder the marker itself.
    let entry = entries[0], next;
    if (!translated() && (!range || block.contains(range.startContainer))) {
      for (const part of entries.slice(1)) {
        const after = range ? range.comparePoint(part.marker, 0) === -1
          : y >= part.marker.getBoundingClientRect().top;
        if (!after) { next = part; break; }
        entry = part;
      }
    }
    if (range) return entry;
    const rect = entry.block.getBoundingClientRect();
    const top = entry.marker?.getBoundingClientRect().top ?? rect.top;
    const bottom = next?.marker.getBoundingClientRect().top ?? rect.bottom;
    return { ...entry, t: clamp((y - top) / Math.max(1, bottom - top), 0, 1) };
  }

  function selection(range) {
    const start = range.startContainer;
    const node = start.nodeType === 1 ? start.childNodes[range.startOffset] ?? start : start;
    const entry = atPoint(node, undefined, range);
    if (entry && (entry.bbox || markers.get(entry.page)?.hasAttribute("data-source"))) return entry;
  }

  function focal() {
    const rect = article.getBoundingClientRect(), y = focalY();
    // Hit testing avoids measuring every paragraph on each scroll. Include
    // elements behind non-modal popovers, and the innermost list item first.
    for (const el of document.elementsFromPoint(rect.left + rect.width / 2, y)) {
      if (!article.contains(el)) continue;
      const entry = atPoint(el, y);
      if (entry && containsY(entry.block.getBoundingClientRect(), y)) return entry;
      const slot = el.closest(".slice-placeholder");
      if (slot && !slot.closest(TRANSLATION_SELECTOR)) {
        const crop = el.closest("img[data-bbox]");
        const block = crop ?? slot;
        const bounds = block.getBoundingClientRect();
        const page = Number(crop?.dataset.page ?? slot.dataset.pages?.split(",")[0] ?? slot.id.slice(5));
        return { block, page, bbox: box(crop?.dataset.bbox), t: clamp((y - bounds.top) / bounds.height, 0, 1) };
      }
    }
  }

  function hit(page, x, y) {
    const entry = nearest(pages.get(page), x, y);
    if (entry) return entry;
    const held = slots.get(page);
    if (held) {
      const crops = held.flatMap(slot => [...slot.querySelectorAll('img[data-page="' + page + '"][data-bbox]')]
        .filter(img => !img.closest(TRANSLATION_SELECTOR))
        .map(block => ({ block, bbox: box(block.dataset.bbox) })));
      return { page, held: true, ...(nearest(crops, x, y) ?? { block: held[0] }) };
    }
    const block = markers.get(page);
    if (block?.matches(".slice-placeholder")) return { page, block, full: true };
  }
  return { atPoint, selection, focal, hit };
}

function imageUrl(root, page, [w, h], width) {
  const need = width * devicePixelRatio * (window.visualViewport?.scale ?? 1);
  const cap = 4000 / Math.max(w, h);
  const url = root + "/" + page;
  if (need <= w * Math.min(2, cap) * 1.15) return url;
  return url + (need <= w * Math.min(2.6, cap) * 1.15 ? "?tier=med&r=1" : "?tier=hq&r=1");
}

// Stages have permanent geometry. Only nearby pages hold image resources.
function pageFlow(viewport, root, first, sizes, labels) {
  const stages = [];
  const mounted = new Map();
  const pending = new Map();
  let highlighted, timer, observing = false;
  const stageFor = page => stages[page - first];
  const urlFor = page => imageUrl(root, page, sizes[page - first],
    stageFor(page).getBoundingClientRect().width);

  function mount(page) {
    if (mounted.has(page)) return;
    const img = new Image();
    img.alt = "第 " + (labels[page - first] || page) + " 页原图";
    img.draggable = false;
    img.src = urlFor(page);
    stageFor(page).prepend(img);
    mounted.set(page, img);
  }
  function cancelPending(page) {
    pending.get(page)?.removeAttribute("src");
    pending.delete(page);
  }
  function unload(page) {
    cancelPending(page);
    const img = mounted.get(page);
    img.removeAttribute("src");
    img.remove();
    mounted.delete(page);
  }

  // Binary search also works over gaps and mixed portrait/landscape pages.
  function pageAt(y) {
    let lo = 0, hi = stages.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (stages[mid].getBoundingClientRect().bottom < y) lo = mid + 1;
      else hi = mid;
    }
    return first + lo;
  }
  function prune() {
    const bounds = viewport.getBoundingClientRect();
    const low = pageAt(bounds.top) - 6, high = pageAt(bounds.bottom) + 6;
    for (const page of mounted.keys()) {
      if (page !== highlighted && (page < low || page > high)) unload(page);
    }
  }
  const observer = new IntersectionObserver(entries => {
    if (!observing) return;
    for (const entry of entries) {
      if (entry.isIntersecting) mount(Number(entry.target.dataset.page));
    }
    prune();
  }, { root: viewport, rootMargin: "120% 0px" });

  function start() {
    if (observing) return;
    if (!stages.length) {
      const fragment = document.createDocumentFragment();
      for (const [index, [w, h]] of sizes.entries()) {
        const stage = document.createElement("div");
        stage.className = "pdf-page-stage";
        stage.dataset.page = first + index;
        stage.style.aspectRatio = w + " / " + h;
        const overlay = document.createElement("div");
        overlay.className = "pdf-overlay";
        stage.append(overlay);
        stages.push(stage);
        fragment.append(stage);
      }
      viewport.append(fragment);
    }
    observing = true;
    for (const stage of stages) observer.observe(stage);
  }
  function stop() {
    observing = false;
    clearTimeout(timer);
    observer.disconnect();
    highlightBbox();
    for (const page of mounted.keys()) unload(page);
  }
  function refreshTiers() {
    clearTimeout(timer);
    timer = setTimeout(() => {
      for (const [page, img] of mounted) {
        const url = urlFor(page);
        if (url === pending.get(page)?.getAttribute("src")) continue;
        cancelPending(page);
        if (url === img.getAttribute("src")) continue;
        const next = new Image();
        pending.set(page, next);
        next.src = url;
        next.decode().then(() => {
          if (pending.get(page) === next && urlFor(page) === url) img.src = url;
        }).catch(() => {
          // Retain the current image on network failure or cancellation.
        }).finally(() => {
          if (pending.get(page) === next) pending.delete(page);
        });
      }
    }, 250);
  }
  function highlightBbox(page, bbox) {
    if (highlighted != null) stageFor(highlighted).querySelector(".pdf-bbox")?.remove();
    highlighted = undefined;
    if (!bbox || !stageFor(page)) return;
    const [l, t, r, b] = bbox;
    const box = document.createElement("div");
    box.className = "pdf-bbox";
    Object.assign(box.style, {
      left: l * 100 + "%", top: t * 100 + "%",
      width: (r - l) * 100 + "%", height: (b - t) * 100 + "%",
    });
    stageFor(page).querySelector(".pdf-overlay").append(box);
    highlighted = page;
  }

  return { start, stop, stageFor, pageAt, refreshTiers, highlightBbox, prune };
}

export function startCompare(article, controller) {
  const panel = document.querySelector("#pdf-compare");
  const dialog = document.querySelector("#original-dialog");
  const viewer = panel.querySelector(".pdf-viewer");
  const viewport = viewer.querySelector(".pdf-viewport");
  const toolbar = viewer.querySelector(".pdf-toolbar");
  const output = toolbar.querySelector("output");
  const button = name => toolbar.querySelector('[data-action="' + name + '"]');
  const { pagesRoot, pageSizes, pageLabels, startPage, endPage } = panel.dataset;
  const first = Number(startPage), last = Number(endPage);
  const sizes = JSON.parse(pageSizes), labels = JSON.parse(pageLabels);
  const flow = pageFlow(viewport, pagesRoot, first, sizes, labels);
  const dark = matchMedia("(prefers-color-scheme: dark)");
  let layout = "closed", active = false, zoom = 1, fitMode = "width";
  let lastHeight, lastWidth, returnFocus, pinSnapshot;
  const banner = viewer.querySelector(".pdf-follow");
  const resume = banner.querySelector("button");
  const prompt = viewer.querySelector(".pdf-prompt");
  const tip = viewer.querySelector(".pdf-tip");
  const TIP_KEY = "readweb-compare-tip-dismissed";
  function syncTip() {
    if (!tip) return;
    let dismissed = false;
    try { dismissed = localStorage.getItem(TIP_KEY) === "true"; } catch {}
    tip.hidden = dismissed || viewer.parentElement !== panel || !active;
  }
  let index = spatialIndex(article);
  let reading, stickyBlock, manualPage, lastBrowse, promptTimer, motion;
  let highlighted, initialFollow, invalidated, webY = scrollY;
  let appliedTop, remainder = 0;

  function setAppearance(invert) {
    viewer.classList.toggle("pdf-inverted", invert);
    button("invert").textContent = invert ? "原色" : "夜间反相";
  }
  const schemeName = () => {
    const pref = document.documentElement.dataset.theme;
    return pref === "dark" || pref === "light" ? pref : (dark.matches ? "dark" : "light");
  };
  const schemeKey = () => "readweb-pdf-invert-" + schemeName();
  function appearance() {
    let invert = schemeName() === "dark";
    try { invert = JSON.parse(localStorage.getItem(schemeKey())) ?? invert; } catch {}
    setAppearance(invert);
  }
  dark.addEventListener("change", appearance);
  document.addEventListener("readweb:theme", appearance);
  appearance();

  function snapshot(x = lastWidth / 2, y = lastHeight / 2) {
    if (pinSnapshot) return pinSnapshot;
    if (!active || !viewport.clientWidth) return;
    const bounds = viewport.getBoundingClientRect();
    // Scroll offsets can be rounded to whole pixels. Carry the fractional
    // part across zoom steps only while the user hasn't scrolled away.
    const targetY = bounds.top + y + (viewport.scrollTop === appliedTop ? remainder : 0);
    const page = flow.pageAt(targetY);
    const stage = flow.stageFor(page).getBoundingClientRect();
    return {
      page, ny: (targetY - stage.top) / stage.height,
      nx: (bounds.left + x - stage.left) / stage.width, zoom, fitMode,
    };
  }

  function updatePage() {
    if (!active) return;
    const page = flow.pageAt(viewport.getBoundingClientRect().top + viewport.clientHeight / 2);
    const label = labels[page - first];
    const text = label && label !== String(page) ? label + " · PDF " + page : "第 " + page + " 页";
    if (output.textContent !== text) output.textContent = text;
    flow.prune();
  }

  function position({ page, ny, nx = 0.5 }, x = viewport.clientWidth / 2, y = viewport.clientHeight / 2) {
    stopMotion();
    const stage = flow.stageFor(page).getBoundingClientRect();
    const bounds = viewport.getBoundingClientRect();
    const top = viewport.scrollTop + stage.top - bounds.top + ny * stage.height - y;
    viewport.scrollTop = top;
    appliedTop = viewport.scrollTop;
    remainder = Math.abs(top - appliedTop) < 1 ? top - appliedTop : 0;
    viewport.scrollLeft += stage.left - bounds.left + nx * stage.width - x;
    updatePage();
  }

  function measure(state, x, y) {
    const [w, h] = sizes[state.page - first];
    fitMode = state.fitMode;
    const width = viewport.clientWidth;
    zoom = fitMode === "width" ? 1 : fitMode === "page"
      ? Math.min(1, (viewport.clientHeight - 16) * w / (h * width)) : state.zoom;
    viewport.style.setProperty("--pdf-fit-width", width + "px");
    viewport.style.setProperty("--pdf-zoom", zoom);
    for (const mode of ["width", "page"]) button(mode).setAttribute("aria-pressed", String(mode === fitMode));
    button("minus").disabled = zoom <= 0.5;
    button("plus").disabled = zoom >= 3;
    lastWidth = viewport.clientWidth;
    lastHeight = viewport.clientHeight;
    position(state, x, y);
    flow.refreshTiers();
  }
  new ResizeObserver(() => {
    // A notice can change the sticky bar height without a window resize.
    if (active && viewport.clientWidth && (viewport.clientWidth !== lastWidth ||
        viewport.clientHeight !== lastHeight)) measure(snapshot());
  }).observe(viewport);
  window.visualViewport?.addEventListener("resize", flow.refreshTiers);

  function changeZoom(step, mode, x, y) {
    const state = snapshot(x, y);
    state.fitMode = mode;
    state.zoom = clamp(Math.round((zoom + step) * 100) / 100, 0.5, 3);
    if (mode === "page") state.ny = 0.5;
    measure(state, x, y);
  }
  viewport.addEventListener("wheel", event => {
    if (!event.deltaY) return;
    if (!(event.ctrlKey || event.metaKey)) {
      // Firefox can chain a wheel starting at the boundary to the window
      // even with overscroll-behavior: contain. Leave in-page scrolling native.
      const limit = viewport.scrollHeight - viewport.clientHeight;
      if (event.deltaY < 0 ? viewport.scrollTop <= 0 : viewport.scrollTop >= limit - 0.5) {
        event.preventDefault();
      }
      return;
    }
    event.preventDefault();
    const rect = viewport.getBoundingClientRect();
    changeZoom(event.deltaY < 0 ? 0.1 : -0.1, "manual", event.clientX - rect.left, event.clientY - rect.top);
  }, { passive: false });

  function showPage(page, ny = 0, nx = 0.5) {
    if (!active || !flow.stageFor(page)) return;
    position({ page, ny, nx }, undefined, ny === 0 ? 0 : undefined);
  }

  function closeDialog() {
    if (dialog.open) dialog.close();
    if (returnFocus?.isConnected) returnFocus.focus({ preventScroll: true });
    returnFocus = null;
  }
  function hide() {
    stopMotion();
    highlighted = reading = stickyBlock = null;
    showBanner();
    prompt.hidden = true;
    if (tip) tip.hidden = true;
    active = false;
    if (viewer.parentElement === dialog) {
      closeDialog();
      panel.append(viewer);
    }
    flow.stop();
  }
  function display(host, state) {
    if (host !== viewer.parentElement) {
      if (host === panel) closeDialog();
      host.append(viewer);
    }
    if (host === dialog && !dialog.open) {
      returnFocus = document.activeElement;
      dialog.showModal();
    }
    button("pin").hidden = host !== dialog || layout !== "closed" || !controller.canSplit;
    active = true;
    flow.start();
    syncTip();
    if (state) measure(state);
    else {
      const page = viewportPage(article)?.page ?? first;
      measure({ page, ny: 0, fitMode, zoom }, undefined, 0);
    }
  }

  function setLayout(next, state) {
    const previous = layout;
    layout = next.layout;
    if (layout !== "closed") display(layout === "modal" ? dialog : panel, state);
    else if (previous !== "closed") hide();
    else if (active && dialog.open) display(dialog, state); // Resize during quick peek.
    pinSnapshot = null;
    initialFollow = !state && viewer.parentElement === panel && active;
  }

  document.addEventListener("readweb:layout", () => {
    webY = scrollY;
    if (!active || viewer.parentElement !== panel) return;
    // Layout compensation emits its own window scroll. Preserve the viewer
    // snapshot during dragging and migration; sample only on a fresh open.
    if (initialFollow) {
      initialFollow = false;
      follow(true);
    } else if (!reading) reading = index.focal() ?? viewportPage(article);
  });

  function highlight(entry) {
    if (highlighted?.block === entry?.block && highlighted?.page === entry?.page &&
        highlighted?.bbox === entry?.bbox) return;
    highlighted = entry;
    flow.highlightBbox(entry?.page, entry?.bbox);
  }

  function showBanner(page) {
    if (manualPage === page && (!page || resume.dataset.page === String(reading.page))) return;
    manualPage = page;
    banner.hidden = !page;
    if (!page) return;
    banner.querySelector("span").textContent = page === reading.page
      ? "已暂停自动跟随 · " : "已手动浏览第 " + page + " 页 · ";
    resume.textContent = "回到当前第 " + reading.page + " 页";
    resume.dataset.page = reading.page;
  }

  function stopMotion() {
    cancelAnimationFrame(motion);
    motion = 0;
  }

  // A native smooth scroll would also emit untagged scroll events. Record
  // the actual (rounded/clamped) offset of every frame we apply ourselves.
  function center(page, ny, nx) {
    stopMotion();
    const from = viewport.scrollTop, left = viewport.scrollLeft;
    const stage = flow.stageFor(page).getBoundingClientRect();
    const bounds = viewport.getBoundingClientRect();
    const dy = stage.top - bounds.top + ny * stage.height - viewport.clientHeight / 2;
    const dx = stage.left - bounds.left + nx * stage.width - viewport.clientWidth / 2;
    const start = performance.now();
    function step(now) {
      if (viewport.scrollTop !== appliedTop) return stopMotion();
      const t = 1 - Math.pow(1 - clamp((now - start) / 160, 0, 1), 3);
      viewport.scrollTop = from + dy * t;
      viewport.scrollLeft = left + dx * t;
      appliedTop = viewport.scrollTop;
      remainder = 0;
      motion = t < 1 ? requestAnimationFrame(step) : 0;
    }
    if (Math.abs(dy) > viewport.clientHeight * 2 || matchMedia("(prefers-reduced-motion: reduce)").matches) {
      position({ page, ny, nx });
    } else motion = requestAnimationFrame(step);
  }

  function follow(force = false) {
    if (!active || viewer.parentElement !== panel) return;
    const moved = scrollY !== webY;
    webY = scrollY;
    if (!force && !moved && !invalidated) return;
    invalidated = false;
    if (!force && stickyBlock?.isConnected && containsY(stickyBlock.getBoundingClientRect(), focalY())) return;
    stickyBlock = null;
    const entry = index.focal() ?? (force ? reading ?? viewportPage(article) : undefined);
    if (!entry || !flow.stageFor(entry.page)) return;
    const changed = reading?.page !== entry.page;
    reading = entry;
    if (manualPage && !force && !(moved && changed && performance.now() - lastBrowse >= 8000)) {
      showBanner(manualPage);
      return;
    }
    showBanner();
    const { page, bbox, t = entry.page_offset ?? 0.5 } = entry;
    const [l, top, r, bottom] = bbox ?? [0, 0, 1, 1];
    const ny = top + t * (bottom - top), nx = (l + r) / 2;
    const stage = flow.stageFor(page).getBoundingClientRect();
    const bounds = viewport.getBoundingClientRect();
    const relative = (stage.top - bounds.top + ny * stage.height) / viewport.clientHeight;
    const newPage = highlighted?.page !== page;
    const newBlock = highlighted?.block !== entry.block;
    highlight(entry);
    if (force || changed || newPage || relative < 0.2 || relative > 0.8) {
      if (force) position({ page, ny, nx });
      else if (!motion || changed || newPage || newBlock) center(page, ny, nx);
    }
  }

  viewport.addEventListener("scroll", () => {
    updatePage();
    if (!active || viewport.scrollTop === appliedTop) return;
    stopMotion();
    appliedTop = viewport.scrollTop;
    remainder = 0;
    lastBrowse = performance.now();
    if (viewer.parentElement !== panel || !reading) return;
    const page = flow.pageAt(viewport.getBoundingClientRect().top + viewport.clientHeight / 2);
    if (manualPage || page !== reading.page) showBanner(page);
  }, { passive: true });
  for (const type of ["wheel", "touchmove", "keydown", "pointerdown"]) {
    viewport.addEventListener(type, () => {
      stopMotion();
      if (manualPage) lastBrowse = performance.now();
    }, { passive: true });
  }
  resume.addEventListener("click", () => {
    showBanner();
    follow(true);
  });
  document.addEventListener("readweb:unlocked", () => {
    index = spatialIndex(article);
    invalidated = true;
    if (stickyBlock && !stickyBlock.isConnected) {
      stickyBlock = null;
      prompt.hidden = true;
    }
  });

  function locate(entry) {
    if (!entry || !(entry.page >= first && entry.page <= last)) return false;
    if (!active) display(dialog);
    stickyBlock = null;
    showBanner();
    prompt.hidden = true;
    highlight(entry);
    const { page, bbox } = entry;
    if (bbox) showPage(page, (bbox[1] + bbox[3]) / 2, (bbox[0] + bbox[2]) / 2);
    else showPage(page);
    return true;
  }

  function openSource(link) {
    const page = Number(link.dataset.source.match(/\/pages\/(\d+)/)?.[1] ??
      link.closest("[data-page]")?.dataset.page);
    return locate({ page, bbox: box(link.dataset.bbox || link.dataset.nextBbox) });
  }
  article.addEventListener("click", event => {
    if (!event.altKey || event.detail !== 1 || event.defaultPrevented || !getSelection().isCollapsed ||
        event.target.closest("a,button,[data-source]")) return;
    locate(index.atPoint(event.target, event.clientY));
  });

  function message(text, href) {
    prompt.replaceChildren(text);
    if (href) {
      const link = document.createElement("a");
      link.href = href;
      link.textContent = "前往对应章节";
      prompt.append(link);
    }
    prompt.hidden = false;
    clearTimeout(promptTimer);
    promptTimer = setTimeout(() => { prompt.hidden = true; }, 6000);
  }

  viewport.addEventListener("click", event => {
    const stage = event.target.closest(".pdf-page-stage");
    if (!stage) return;
    const page = Number(stage.dataset.page);
    const rect = stage.getBoundingClientRect();
    const x = clamp((event.clientX - rect.left) / rect.width, 0, 1);
    const y = clamp((event.clientY - rect.top) / rect.height, 0, 1);
    const entry = index.hit(page, x, y);
    prompt.hidden = true;
    if (!entry) {
      if ((page === first && panel.dataset.sharedStart === "true") ||
          (page === last && panel.dataset.sharedEnd === "true")) {
        message("该区域可能属于相邻章节，", "/read/" + article.dataset.doc + "/@p" + page + "?y=" + y.toFixed(4));
      }
      return;
    }
    stopMotion();
    showBanner();
    if (viewer.parentElement === dialog) close();
    else highlight(entry);
    const target = entry.marker ?? entry.block;
    reading = { ...entry, t: y };
    stickyBlock = target;
    const bounds = target.getBoundingClientRect();
    const offset = entry.full ? y * bounds.height : 8;
    window.scrollBy({ top: bounds.top + offset - focalY(), behavior: "instant" });
    const notice = entry.held ? "该段等待相邻页解析" : "";
    if (active && notice) message(notice);
    document.dispatchEvent(new CustomEvent("readweb:emphasize", {
      detail: { block: entry.block, notice: active ? "" : notice },
    }));
  });

  function close() {
    if (layout === "closed") hide();
    else controller.setCompareOpen(false);
  }
  dialog.addEventListener("cancel", event => {
    if (viewer.parentElement !== dialog) return;
    event.preventDefault();
    close();
  });
  dialog.addEventListener("close", () => {
    if (!dialog.open && viewer.parentElement === dialog) close();
  });
  function menu(open) {
    button("more").setAttribute("aria-expanded", String(open));
  }
  viewer.addEventListener("keydown", event => {
    if (event.key === "Escape" && button("more").getAttribute("aria-expanded") === "true") {
      event.preventDefault();
      menu(false);
      button("more").focus({ preventScroll: true });
    }
  });
  document.addEventListener("pointerdown", event => {
    if (!toolbar.contains(event.target)) menu(false);
  });
  toolbar.addEventListener("click", event => {
    const action = event.target.closest("button")?.dataset.action;
    if (!action) return;
    if (action === "more") return menu(button("more").getAttribute("aria-expanded") !== "true");
    menu(false);
    if (action === "close") close();
    if (action === "pin") {
      pinSnapshot = snapshot();
      closeDialog();
      controller.setCompareOpen(true);
    }
    if (action === "invert") {
      const invert = !viewer.classList.contains("pdf-inverted");
      setAppearance(invert);
      try { localStorage.setItem(schemeKey(), String(invert)); } catch {}
    }
    if (action === "width" || action === "page") changeZoom(0, action);
    if (action === "minus" || action === "plus") changeZoom(action === "plus" ? 0.1 : -0.1, "manual");
  });

  if (tip) {
    tip.querySelector("button")?.addEventListener("click", () => {
      try { localStorage.setItem(TIP_KEY, "true"); } catch {}
      tip.hidden = true;
    });
  }
  const shortcut = document.querySelector("#rail-shortcut");
  document.addEventListener("keydown", event => {
    if (event.code !== "KeyP" || (shortcut && !shortcut.checked) || event.defaultPrevented ||
        event.repeat || event.isComposing || event.metaKey || event.altKey || event.ctrlKey ||
        !(event.target instanceof Element) || event.target.isContentEditable ||
        event.target.closest("input,textarea,select,[role=textbox]") || document.querySelector("dialog[open]")) return;
    event.preventDefault();
    if (event.shiftKey) locate(index.focal() ?? reading ?? viewportPage(article));
    else controller.setCompareOpen(layout === "closed");
  });

  return {
    setLayout, snapshot, openSource, follow,
    selection: range => index.selection(range),
    // Near the bottom of an unparsed page, the *next* page can occupy
    // most of the window. Keep the requested page first in the parser queue.
    get pendingPage() {
      if (reading?.full && stickyBlock?.isConnected &&
          containsY(stickyBlock.getBoundingClientRect(), focalY())) return reading.page;
    },
  };
}
