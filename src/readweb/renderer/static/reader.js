import { anchors, envelopes, originalBlock, serializeRange, viewportPage } from "./reader_pages.mjs";
import { reconnectDelay, terminalEventStreamStatus } from "./reader_connection.mjs";
import { startAnnotations } from "./reader_annotations.mjs";
import { startToc } from "./reader_toc.mjs";

const dialog = document.querySelector("#original-dialog");
let compare;
document.addEventListener("click", (event) => {
  const link = event.target.closest("[data-source]");
  if (!link) return;
  event.preventDefault();
  if (compare?.openSource(link)) return;
  dialog.querySelector("img").src = link.dataset.source;
  const box = dialog.querySelector(".original span");
  box.hidden = !link.dataset.bbox;
  if (!box.hidden) {
    const [l, t, r, b] = link.dataset.bbox.split(",").map(Number);
    Object.assign(box.style, {
      left: l * 100 + "%",
      top: t * 100 + "%",
      width: (r - l) * 100 + "%",
      height: (b - t) * 100 + "%",
    });
  }
  dialog.showModal();
});

function watchFragments(article) {
  // Native fragment navigation selects the first ID, even inside a translation.
  function correctFragment() {
    const page = location.hash.match(/^#page-(\d+)$/);
    if (!page && !/^#p\d+-b\d+$/.test(location.hash)) return;
    const node = page ? anchors(article).get(Number(page[1]))
      : originalBlock(article, location.hash.slice(1));
    if (node && document.getElementById(node.id) !== node) node.scrollIntoView();
  }
  addEventListener("hashchange", correctFragment);
  // Activating the same fragment again does not fire hashchange.
  document.addEventListener("click", (event) => {
    if (!event.defaultPrevented && event.target.closest("a[href]")?.href === location.href) {
      requestAnimationFrame(correctFragment);
    }
  });
  return correctFragment;
}

function startReader(article, updateToc, correctFragment) {
  const doc = article.dataset.doc;
  const slug = article.dataset.chapter;
  const base = "/api/docs/" + doc;
  const client = globalThis.crypto?.randomUUID?.() ?? Math.random().toString(36).slice(2);
  const pages = document.querySelector("#pdf-compare").dataset;
  const labels = JSON.parse(pages.pageLabels);
  const first = Number(pages.startPage);
  const storageKey = "readweb-progress:" + doc;
  const output = document.querySelector("#current-page");
  const notice = document.querySelector("#reader-notice");
  const noticeButton = notice.querySelector("button");
  const noticeSettings = notice.querySelector("a");
  let source;
  let streamEpoch = 0;
  let reconnectAttempts = 0;
  let queue = [];
  let paused = false;
  let reconnectTimer;
  let hiddenTimer;
  let unlockTimer;
  let dwellTimer;
  let frame = 0;
  let lastScroll = -Infinity;
  let current;
  let latestProgress;
  let sentPage;
  let lastSave = 0;

  const top = (node) => node.getBoundingClientRect().top;
  const clamp = (value) => Math.min(1, Math.max(0, value));
  const stages = () => [...article.children].filter((node) => node.matches("section[data-slot]"));

  function post(path, data, keepalive = false) {
    return fetch(base + path, {
      method: "POST", keepalive,
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
    });
  }

  function capture() {
    current = viewportPage(article);
    if (!current) return;
    const label = labels[current.page - first];
    output.textContent = label && label !== String(current.page)
      ? "第 " + label + " 页 · PDF " + current.page : "第 " + current.page + " 页";
    latestProgress = {
      chapter_slug: slug, page: current.page, page_offset: current.page_offset,
      updated_at: new Date().toISOString(),
    };
  }

  function save(keepalive = false) {
    if (!latestProgress) return;
    try { localStorage.setItem(storageKey, JSON.stringify(latestProgress)); } catch {}
    if (keepalive || performance.now() - lastSave >= 2000) {
      lastSave = performance.now();
      post("/progress", latestProgress, keepalive).catch(() => {});
    }
  }

  function sendCursor(hidden = false) {
    const page = compare.pendingPage ?? current?.page;
    if (paused || !page || (!hidden && page === sentPage)) return;
    if (!hidden) sentPage = page;
    post("/cursor", { chapter_slug: slug, client_id: client, page, hidden }, hidden)
      .then((response) => { if (!response.ok && !hidden) sentPage = undefined; })
      .catch(() => { if (!hidden) sentPage = undefined; });
  }

  function update() {
    frame = 0;
    capture();
    updateToc();
    compare.follow();
    save();
    clearTimeout(dwellTimer);
    if (!document.hidden) dwellTimer = setTimeout(sendCursor, 250);
  }

  function scrolled(event) {
    if (event.target.closest?.("#pdf-compare, #original-dialog")) return;
    lastScroll = performance.now();
    if (!frame) frame = requestAnimationFrame(update);
    planUnlock();
  }

  function noticeFor(text, label, action, settings = false) {
    notice.hidden = !text;
    notice.querySelector("span").textContent = text;
    noticeSettings.hidden = !settings;
    noticeButton.hidden = !label;
    noticeButton.textContent = label || "";
    noticeButton.onclick = action || null;
  }

  function closeStream() {
    streamEpoch += 1;
    source?.close();
    source = undefined;
    clearTimeout(reconnectTimer);
  }

  function reconnect(delay) {
    closeStream();
    queue = [];
    clearTimeout(unlockTimer);
    if (!paused && !document.hidden) reconnectTimer = setTimeout(connect, delay);
  }

  function connect() {
    if (source || paused || document.hidden) return;
    const params = new URLSearchParams({
      gen: article.dataset.renderGen, slots: stages().map((slot) => slot.dataset.slot).join(","),
      client_id: client,
    });
    const endpoint = base + "/chapters/" + encodeURIComponent(slug) + "/events";
    const connection = new EventSource(endpoint + "?" + params);
    source = connection;
    connection.onerror = async () => {
      if (source !== connection) return;
      closeStream();
      const epoch = streamEpoch;
      const status = await terminalEventStreamStatus(endpoint);
      if (epoch !== streamEpoch || paused || document.hidden) return;
      if (status) {
        paused = true;
        reconnect(0);
        if (status === 401) noticeFor("当前会话已结束。", "登录", () => location.assign("/login"));
        if (status === 403) noticeFor("当前请求无法访问文档。");
        if (status === 404) noticeFor("此文档或章节已不存在。", "返回书架", () => location.assign("/"));
        return;
      }
      reconnect(reconnectDelay(reconnectAttempts++));
    };
    source.addEventListener("unlock", (event) => {
      queue.push(JSON.parse(event.data).batches);
      planUnlock();
    });
    source.addEventListener("status", (event) => {
      reconnectAttempts = 0;
      const { pages, language, engine_error: engineError, engine_enabled: enabled, login_required: loginRequired } = JSON.parse(event.data);
      if (loginRequired) {
        paused = true;
        reconnect(0);
        noticeFor("当前会话已结束。", "登录", () => location.assign("/login"));
        return;
      }
      if (language && !document.documentElement.lang) document.documentElement.lang = language;
      const states = Object.values(pages);
      const transient = states.includes("transient_failed") &&
        !states.includes("engine_settings_changed") && !states.includes("engine_unavailable");
      if (engineError || transient) {
        const kind = engineError ? "engine_config_error" : "transient_failed";
        const failed = Object.keys(pages).filter((page) => pages[page] === kind);
        const retry = async () => {
          noticeButton.disabled = true;
          try {
            const targets = failed.length ? failed.map(Number) : [current?.page ?? first];
            const responses = await Promise.all(targets.map((page) => post("/reparse", {
              chapter_slug: slug, page, action: "retry",
            })));
            if (responses.some((response) => !response.ok)) throw new Error();
            if ((await Promise.all(responses.map((response) => response.json()))).some((result) => result.reload)) {
              save(true);
              location.reload();
            }
          } catch {
            if (noticeButton.onclick === retry) {
              noticeFor("无法重试解析，请检查引擎设置。", "重试", retry, true);
            }
          } finally {
            noticeButton.disabled = false;
          }
        };
        noticeFor(engineError || "网络或服务繁忙，自动重试已结束。", "重试", retry, !!engineError);
      } else if (states.includes("engine_settings_changed")) {
        noticeFor("引擎设置已更改，请重新提交待处理的解析任务。", "解析选项",
          () => document.querySelector("#parse-dialog").showModal());
      } else if (states.includes("engine_unavailable")) {
        noticeFor("解析引擎不可用，请安装对应依赖或检查引擎设置。", "设置", () => location.assign("/#settings"));
      } else if (states.includes("fatal_failed")) {
        noticeFor("重试失败，已保留上次的解析结果。");
      } else if (!enabled && stages().length) {
        noticeFor("启用解析引擎后可解锁正文。", "设置", () => location.assign("/#settings"));
      } else {
        noticeFor("");
      }
    });
    source.addEventListener("invalidate", () => {
      paused = true;
      reconnect(0);
      noticeFor("解析结果已更新，点击刷新本章", "刷新", () => location.reload());
    });
    source.addEventListener("gone", () => {
      paused = true;
      reconnect(0);
      noticeFor("此文档已删除。", "返回书架", () => location.assign("/"));
    });
  }

  function planUnlock() {
    clearTimeout(unlockTimer);
    if (!queue.length) return;
    const currentSlots = new Map(stages().map((node) => [node.dataset.slot, node]));
    const needsAnchor = queue.flat().some((batch) => batch.replace_slots.some((id) => {
      const node = currentSlots.get(id);
      return !node || top(node) < innerHeight;
    }));
    const wait = needsAnchor ? Math.max(0, 150 - (performance.now() - lastScroll)) : 0;
    unlockTimer = setTimeout(() => {
      if (needsAnchor && performance.now() - lastScroll < 150) planUnlock();
      else requestAnimationFrame(() => {
        if (needsAnchor && performance.now() - lastScroll < 150) planUnlock();
        else applyUnlocks();
      });
    }, wait);
  }

  function applyUnlocks() {
    if (!queue.length || paused) return;
    const scheduled = queue;
    queue = [];
    const viewport = envelopes(article).find((range) => range.start <= 0 && range.end > 0);
    const proportion = viewport && clamp(-viewport.start / (viewport.end - viewport.start));
    const children = [...article.children];
    const anchor = children.find((node) => {
      const rect = node.getBoundingClientRect();
      return rect.bottom > 0 && rect.top < innerHeight;
    });
    const before = anchor && top(anchor);
    const affected = new Set();
    for (const batches of scheduled) {
      const map = new Map(stages().map((slot) => [slot.dataset.slot, slot]));
      const replacements = batches.map((batch) => ({
        nodes: batch.replace_slots.map((id) => map.get(id)), html: batch.html,
      }));
      if (replacements.some(({ nodes }) => !nodes.length || nodes.some((n, i) => (
        !n || (i > 0 && nodes[i - 1].nextElementSibling !== n)
      )))) {
        reconnect(0);
        break;
      }
      for (const { nodes, html } of replacements) {
        const template = document.createElement("template");
        template.innerHTML = html;
        for (const node of nodes) {
          for (const page of node.dataset.pages.split(",")) affected.add(Number(page));
        }
        nodes[0].replaceWith(template.content);
        for (const node of nodes.slice(1)) node.remove();
      }
    }
    let delta = 0;
    if (anchor?.isConnected) {
      delta = top(anchor) - before;
    } else if (viewport) {
      const after = envelopes(article).find((range) => range.page === viewport.page);
      if (after) delta = after.start + proportion * (after.end - after.start);
    }
    if (Math.abs(delta) > 0.5) window.scrollBy({ top: delta, behavior: "instant" });
    if (affected.size) {
      const pages = [...affected].sort((a, b) => a - b);
      document.dispatchEvent(new CustomEvent("readweb:unlocked", { detail: { pages } }));
    }
    update();
  }

  function restore() {
    const server = JSON.parse(article.dataset.progress);
    let local;
    try { local = JSON.parse(localStorage.getItem(storageKey)); } catch {}
    const saved = local && (!server || Date.parse(local.updated_at) >= Date.parse(server.updated_at))
      ? local : server;
    const hashPage = Number(location.hash.match(/^#page-(\d+)$/)?.[1] || 0);
    if (saved && (hashPage === saved.page || (!location.hash && saved.chapter_slug === slug))) {
      const range = envelopes(article).find((r) => r.page === saved.page);
      if (range) {
        window.scrollBy({ top: range.start + clamp(saved.page_offset) * (range.end - range.start), behavior: "instant" });
      } else if (!hashPage) {
        location.replace("/read/" + doc + "/@p" + saved.page);
        return true;
      }
    }
  }

  for (const type of ["wheel", "touchmove", "scroll"]) addEventListener(type, scrolled, { passive: true });
  addEventListener("resize", update, { passive: true });
  addEventListener("pagehide", () => { save(true); sendCursor(true); closeStream(); });
  addEventListener("pageshow", (event) => { if (event.persisted) { sentPage = undefined; connect(); update(); } });
  document.addEventListener("visibilitychange", () => {
    clearTimeout(hiddenTimer);
    if (document.hidden) {
      clearTimeout(dwellTimer);
      save(true);
      sendCursor(true);
      hiddenTimer = setTimeout(() => reconnect(0), 5000);
    } else {
      sentPage = undefined;
      connect();
      update();
    }
  });
  for (const button of document.querySelectorAll("[data-dialog]")) {
    button.addEventListener("click", () => document.getElementById(button.dataset.dialog).showModal());
  }
  document.querySelector("#jump-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const results = document.querySelector("#jump-results");
    results.replaceChildren();
    try {
      const res = await fetch(base + "/resolve-page?" + new URLSearchParams(new FormData(event.target)));
      if (!res.ok) throw new Error();
      const candidates = await res.json();
      if (candidates.length === 1) {
        document.querySelector("#jump-dialog").close();
        location.assign(candidates[0].url);
        requestAnimationFrame(correctFragment);
      } else if (!candidates.length) {
        results.textContent = "没有匹配的页码";
      } else {
        for (const match of candidates) {
          const li = document.createElement("li");
          const a = document.createElement("a");
          a.href = match.url;
          a.textContent = match.label + " · PDF " + match.page + " · " + match.chapter_title;
          a.onclick = () => document.querySelector("#jump-dialog").close();
          li.append(a);
          results.append(li);
        }
      }
    } catch {
      results.textContent = "无法查询页码";
    }
  });
  document.querySelector("#parse-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = new FormData(event.target);
    const action = values.get("action");
    const status = document.querySelector("#parse-result");
    try {
      const response = await post("/reparse", {
        chapter_slug: slug, action, engine: values.get("engine") || null,
        page: values.get("scope") === "page" ? current?.page : null,
        limit: Number(values.get("limit")),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "解析请求失败");
      if (result.reload) { save(true); location.reload(); }
      else status.textContent = result.queued ? "已安排 " + result.queued + " 页解析" : "没有需要解析的页面";
    } catch (error) {
      status.textContent = error.message;
    }
  });
  requestAnimationFrame(() => {
    correctFragment();
    if (restore()) return;
    update();
    connect();
  });
}

const reader = document.querySelector(".reader-shell article");
if (reader) {
  const correctFragment = watchFragments(reader);
  if (reader.dataset.doc) {
    const [{ createLayout }, { startCompare }] = await Promise.all([
      import("./reader_layout.mjs"), import("./reader_compare.mjs"),
    ]);
    const layout = createLayout(reader);
    const toc = startToc(reader, layout);
    compare = startCompare(reader, layout);
    layout.start(toc, compare);
    startReader(reader, toc.spy, correctFragment);
    startAnnotations(reader, compare);
  } else {
    // Static snapshots have no progress, cursor or event stream.
    const updateToc = startToc(reader);
    requestAnimationFrame(correctFragment);
    let frame = 0;
    addEventListener("scroll", () => {
      if (!frame) frame = requestAnimationFrame(() => {
        frame = 0;
        updateToc();
      });
    }, { passive: true });
  }
}

// Serialize the selected range without touching the live article or extension annotations.
document.addEventListener("copy", (event) => {
  const selection = window.getSelection();
  if (!selection.rangeCount || selection.isCollapsed) return;
  const range = selection.getRangeAt(0);
  const article = document.querySelector("article");
  if (!article.contains(range.commonAncestorContainer)) return;
  const text = serializeRange(range, { latex: true });
  if (!text) return;
  event.clipboardData.setData("text/plain", text);
  event.preventDefault();
});
