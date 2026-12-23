import { anchors, EXCLUDED_SELECTOR } from "./reader_pages.mjs";

function preference(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; }
  catch { return fallback; }
}

function remember(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch {}
}

function headingsIn(article) {
  const headings = new Map();
  for (const h of article.querySelectorAll("h1,h2,h3,h4,h5,h6")) {
    if (!h.id || h.closest(EXCLUDED_SELECTOR) || headings.has(h.id)) continue;
    headings.set(h.id, h);
  }
  return headings;
}

function updateOutline(list, headings) {
  if (list.dataset.sourceKind === "bookmarks") {
    const links = new Map([...list.querySelectorAll("a[data-toc]")].map(a => [a.dataset.toc, a]));
    for (const h of headings.values()) {
      const link = links.get(h.dataset.toc);
      if (link) link.href = "#" + h.id;
    }
    return;
  }

  const entries = [];
  for (const h of headings.values()) {
    const copy = h.cloneNode(true);
    copy.querySelectorAll(EXCLUDED_SELECTOR).forEach(node => node.remove());
    const title = copy.textContent.trim();
    if (title) entries.push({ id: h.id, level: Number(h.localName.slice(1)), title });
  }
  const min = Math.min(...entries.map(entry => entry.level));
  const items = document.createDocumentFragment();
  for (const { id, level, title } of entries) {
    const li = document.createElement("li");
    li.style.setProperty("--depth", level - min);
    const a = document.createElement("a");
    a.href = "#" + id;
    a.textContent = title;
    li.append(a);
    items.append(li);
  }
  list.replaceChildren(items);
}

export function startToc(article, controller) {
  const shell = article.closest(".reader-shell");
  const bar = document.querySelector(".reader-bar");
  const rail = shell.querySelector(".reader-rail");
  const drawer = shell.querySelector(".rail-drawer");
  const toggle = bar.querySelector("#rail-toggle");
  const shortcut = document.querySelector("#rail-shortcut");
  const tabs = [...rail.querySelectorAll('[role="tab"]')];
  const panel = rail.querySelector("#toc-panel");
  const scopes = panel.querySelectorAll(".rail-scope button");
  const chapter = panel.querySelector("#chapter-toc");
  const book = panel.querySelector("#book-toc");
  const filter = panel.querySelector("#toc-filter");
  const empty = panel.querySelector("#toc-empty");
  let docked;
  let standaloneOpen = controller ? undefined : preference("readweb-rail-open", true);
  let layout = "closed", railDocked;
  let list = chapter;
  let headings;
  let targets = [];
  let current;
  let fragmentMargin;

  // Called by the reader's existing animation frame, without another scroll listener.
  function spy() {
    if (rail.hidden || panel.hidden || (!docked && !drawer.open)) return;
    const line = Math.max(bar.getBoundingClientRect().bottom, fragmentMargin) + 2;
    let active;
    let closest = -Infinity;
    for (const { link, node } of targets) {
      const top = node.getBoundingClientRect().top;
      if (top <= line && top > closest) {
        active = link;
        closest = top;
      }
    }
    active ??= targets[0]?.link;
    if (active === current) return;
    current?.removeAttribute("aria-current");
    current = active;
    if (!active) return;
    active.setAttribute("aria-current", "location");
    if (!active.parentElement.hidden && list.scrollHeight > list.clientHeight) {
      // Only move the list. Scrolling ancestors would displace the reading viewport.
      const box = list.getBoundingClientRect();
      const item = active.getBoundingClientRect();
      if (item.top < box.top) list.scrollTop += item.top - box.top;
      else if (item.bottom > box.bottom) list.scrollTop += item.bottom - box.bottom;
    }
  }

  function filterList() {
    const query = filter.value.trim().toLocaleLowerCase();
    let visible = 0;
    for (const li of list.children) {
      li.hidden = !li.textContent.toLocaleLowerCase().includes(query);
      if (!li.hidden) visible++;
    }
    empty.hidden = visible > 0;
    empty.textContent = query ? "没有匹配的目录项" : "随阅读解析自动生成大纲";
  }

  function indexList() {
    const pages = anchors(article);
    targets = [];
    for (const link of list.querySelectorAll("a")) {
      if (list === book && link.dataset.slug !== article.dataset.chapter) continue;
      const id = link.hash.slice(1);
      const node = id.startsWith("page-") ? pages.get(Number(id.slice(5))) : headings.get(id);
      if (node) targets.push({ link, node });
    }
    filter.hidden = list.childElementCount <= 12;
    if (filter.hidden) filter.value = "";
    filterList();
    spy();
  }

  function refresh() {
    headings = headingsIn(article);
    updateOutline(chapter, headings);
    indexList();
  }
  document.addEventListener("readweb:unlocked", refresh);
  filter.addEventListener("input", filterList);

  for (const button of scopes) {
    button.addEventListener("click", () => {
      list = document.getElementById(button.getAttribute("aria-controls"));
      if (list === book && !book.childElementCount) {
        book.append(panel.querySelector("#book-toc-template").content.cloneNode(true));
      }
      for (const other of scopes) other.setAttribute("aria-pressed", String(other === button));
      chapter.hidden = list !== chapter;
      book.hidden = list !== book;
      filter.value = "";
      indexList();
    });
  }

  for (const tab of tabs) {
    tab.addEventListener("click", () => {
      for (const other of tabs) {
        other.setAttribute("aria-selected", String(tab === other));
        other.tabIndex = tab === other ? 0 : -1;
        document.getElementById(other.getAttribute("aria-controls")).hidden = tab !== other;
      }
      spy();
    });
    tab.addEventListener("keydown", event => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.code)) return;
      event.preventDefault();
      const next = event.code === "Home" ? tabs[0] : event.code === "End" ? tabs[1]
        : tabs.find(other => other !== tab);
      next.focus();
      next.click();
    });
  }

  function syncRail() {
    const dockOpen = controller?.dockOpen ?? standaloneOpen;
    rail.hidden = docked && !dockOpen;
    toggle.setAttribute("aria-expanded", String(docked ? dockOpen : drawer.open));
    spy();
  }

  function toggleRail() {
    if (controller && (docked || (layout === "dual" && controller.canDock))) {
      controller.toggleDock();
      if (!controller.dockOpen) toggle.focus({ preventScroll: true });
      return;
    }
    if (docked) {
      standaloneOpen = !standaloneOpen;
      remember("readweb-rail-open", standaloneOpen);
      if (!standaloneOpen) toggle.focus({ preventScroll: true });
    } else if (drawer.open) drawer.close();
    else drawer.showModal();
    syncRail();
  }
  toggle.addEventListener("click", toggleRail);
  rail.querySelector("#rail-close").addEventListener("click", toggleRail);
  drawer.addEventListener("close", syncRail);
  drawer.addEventListener("click", event => {
    if (event.target === drawer || event.target.closest("a[href]")) drawer.close();
  });

  if (shortcut) {
    shortcut.checked = preference("readweb-rail-shortcut", true);
    shortcut.addEventListener("change", () => remember("readweb-rail-shortcut", shortcut.checked));
  }
  document.addEventListener("keydown", event => {
    if ((shortcut && !shortcut.checked) || event.code !== "KeyT" || event.defaultPrevented ||
        event.repeat || event.isComposing || event.metaKey || event.altKey || event.ctrlKey || event.shiftKey ||
        !(event.target instanceof Element) || event.target.isContentEditable ||
        event.target.closest("input,textarea,select,[role=textbox]") ||
        document.querySelector("dialog[open]:not(.rail-drawer)")) return;
    event.preventDefault();
    toggleRail();
  });

  function resize() {
    document.documentElement.style.setProperty("--bar-height", bar.offsetHeight + "px");
    const rootFontSize = parseFloat(getComputedStyle(document.documentElement).fontSize);
    fragmentMargin = rootFontSize * 3.75;
    const wide = layout === "closed"
      ? article.getBoundingClientRect().left - shell.getBoundingClientRect().left >= rootFontSize * 15
      : railDocked;
    if (docked !== wide) {
      docked = wide;
      if (drawer.open) drawer.close();
      if (wide) shell.insertBefore(rail, drawer);
      else drawer.append(rail);
    }
    syncRail();
  }
  refresh();
  const observer = new ResizeObserver(resize);
  for (const node of [shell, article, bar]) observer.observe(node);
  if (controller) return {
    spy,
    get docked() { return docked; },
    setLayout(state) {
      ({ layout, railDocked } = state);
      resize();
    },
  };
  resize();
  return spy;
}
