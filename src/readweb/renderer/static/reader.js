import { anchors, envelopes, originalBlock, serializeRange, viewportPage } from "./reader_pages.mjs";
import { reconnectDelay, terminalEventStreamStatus } from "./reader_connection.mjs";
import { startAnnotations } from "./reader_annotations.mjs";
import { startToc } from "./reader_toc.mjs";
import { startPrefs } from "./reader_prefs.mjs";
import { startReaderActions } from "./reader_actions.mjs";
import { initEngineSettings } from "./engine_settings.mjs";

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

document.querySelector("#note-empty-import")?.addEventListener("click", () => {
  document.querySelector("#import-notes")?.click();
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

function readContext() {
  try {
    const el = document.querySelector("#reader-context");
    return el ? JSON.parse(el.textContent) : {};
  } catch {
    return {};
  }
}

function startReader(article, updateToc, correctFragment, prefs) {
  const ctx = readContext();
  const doc = article.dataset.doc;
  const slug = article.dataset.chapter;
  const base = "/api/docs/" + doc;
  const client = globalThis.crypto?.randomUUID?.() ?? Math.random().toString(36).slice(2);
  const pagesData = document.querySelector("#pdf-compare").dataset;
  const labels = JSON.parse(pagesData.pageLabels);
  const first = Number(pagesData.startPage);
  const storageKey = "readweb-progress:" + doc;
  const output = document.querySelector("#current-page");
  const progressBar = document.querySelector("#reader-progress-bar");
  const notice = document.querySelector("#reader-notice");
  const noticeActionBtn = document.querySelector("#reader-notice-action");
  const noticeSettingsBtn = document.querySelector("#reader-notice-settings");
  const statusCapsule = document.querySelector("#reader-status-capsule");
  const toastEl = document.querySelector("#note-toast");

  let source;
  let streamEpoch = 0;
  let reconnectAttempts = 0;
  let queue = [];
  let paused = false;
  let reconnectTimer;
  let hiddenTimer;
  let unlockTimer;
  let dwellTimer;
  let toastTimer;
  let frame = 0;
  let lastScroll = -Infinity;
  let current;
  let latestProgress;
  let sentPage;
  let lastSave = 0;
  let lastEngineEnabled = true;

  const top = (node) => node.getBoundingClientRect().top;
  const clamp = (value) => Math.min(1, Math.max(0, value));
  const stages = () => [...article.children].filter((node) => node.matches("section[data-slot]"));
  const hasFinalizedContent = () => [...article.children].some((node) => node.matches("[id][data-page]:not(.slice-placeholder)"));

  function toast(text) {
    if (!toastEl) return;
    clearTimeout(toastTimer);
    toastEl.textContent = text;
    toastEl.hidden = false;
    toastTimer = setTimeout(() => { toastEl.hidden = true; }, 3500);
  }

  function post(path, data, keepalive = false) {
    return fetch(base + path, {
      method: "POST", keepalive,
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
    });
  }

  function updateProgressBar() {
    if (!progressBar) return;
    const rect = article.getBoundingClientRect();
    const maxScroll = Math.max(0, rect.height - innerHeight);
    const ratio = maxScroll <= 0 ? 1 : clamp(-rect.top / maxScroll);
    progressBar.style.transform = `scaleX(${ratio.toFixed(4)})`;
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
    updateProgressBar();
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
    noticeSettingsBtn.hidden = !settings;
    noticeActionBtn.hidden = !label;
    noticeActionBtn.textContent = label || "";
    noticeActionBtn.onclick = action || null;
  }

  let capsuleAction = null;
  function setCapsule(state, label, action = null) {
    if (!statusCapsule) return;
    if (!label) {
      statusCapsule.hidden = true;
      capsuleAction = null;
      return;
    }
    statusCapsule.hidden = false;
    statusCapsule.dataset.state = state;
    const textEl = statusCapsule.querySelector(".status-label");
    if (textEl && textEl.textContent !== label) textEl.textContent = label;
    capsuleAction = action;
  }

  statusCapsule?.addEventListener("click", () => {
    if (capsuleAction) capsuleAction();
    else engineSettings?.open();
  });

  function mapProvidersFromSettings(config) {
    if (!config) return [];
    const list = [];
    for (const item of config.local_engine_items || []) {
      list.push({
        id: item.id,
        label: item.label,
        price_label: "本地免费",
        price_per_1k_pages: 0,
        summary: "在本机运行，页面不外发",
        data_use: "在本机运行",
        state: item.state || "ready",
        available: true,
      });
    }
    for (const p of config.providers || []) {
      list.push({
        id: p.id,
        label: p.label,
        price_label: p.price_label || "",
        price_per_1k_pages: p.price_per_1k_pages ?? null,
        summary: p.summary || "",
        data_use: p.data_use || p.privacy_summary || "",
        state: p.state || "disabled",
        available: Boolean(p.available),
      });
    }
    return list;
  }

  const engineSettings = initEngineSettings({
    dialog: document.querySelector("#settings"),
    statusCapsule: null,
    onSaved(config, info) {
      const providers = mapProvidersFromSettings(config);
      const activeId = ctx.doc_engine || config?.default_engine || "";
      if (!ctx.doc_engine && activeId) ctx.doc_engine = activeId;
      const activeProvider = providers.find((p) => p.id === activeId);
      readerActions?.updateContext({
        providers,
        ...(activeId ? { docEngine: activeId } : {}),
        ...(activeProvider ? {
          docEngineLabel: activeProvider.label,
          docEnginePricePer1k: activeProvider.price_per_1k_pages,
          docEnginePriceLabel: activeProvider.price_label,
        } : {}),
      });
      if (info?.enabledFirst) {
        if (!hasFinalizedContent()) {
          // Empty chapter just got its first service: close and smoothly reload to start unlocking
          engineSettings?.close();
          save(true);
          location.reload();
        } else {
          sentPage = undefined;
          sendCursor(false);
          reconnect(0);
        }
      } else if (!lastEngineEnabled && config?.engine_status?.has_available) {
        sentPage = undefined;
        sendCursor(false);
        reconnect(0);
      }
    },
  });

  noticeSettingsBtn?.addEventListener("click", () => engineSettings?.open());

  const readerActions = startReaderActions({
    doc,
    slug,
    base,
    meta: ctx,
    getCurrentPage: () => current?.page ?? first,
    saveProgress: save,
    openEngineSettings: () => engineSettings?.open(),
    openPrefs: (anchorEl) => prefs?.open(anchorEl),
    correctFragment,
    toast,
    onEngineChanged() {
      sentPage = undefined;
      sendCursor(false);
      reconnect(0);
    },
  });

  function updatePlaceholders(pagesMap, enabled) {
    const slots = stages();
    if (!slots.length) return;
    const errorStates = new Set(["transient_failed", "fatal_failed", "engine_config_error", "engine_unavailable"]);
    for (const slot of slots) {
      const isFull = slot.dataset.slotKind === "full" || slot.dataset.slot?.endsWith(":full");
      const pageNum = Number(slot.dataset.pages?.split(",")[0] || 0);
      const pageState = pageNum ? pagesMap[String(pageNum)] ?? pagesMap[pageNum] : undefined;
      let nextState = "idle";
      let nextLabel = isFull ? "本页尚未解析" : "跨页段落，等待相邻页识别后合并显示";

      if (!isFull) {
        nextState = "waiting";
      } else if (errorStates.has(pageState)) {
        nextState = "error";
        nextLabel = "本页识别失败，可先阅读原页";
      } else if (pageState === "parsing") {
        nextState = "parsing";
        nextLabel = "正在识别本页…";
      } else if (pageState === "queued") {
        nextState = "queued";
        nextLabel = "即将识别…";
      } else if (!enabled || pageState === "engine_disabled") {
        nextState = "disabled";
        nextLabel = "原页图 · 开启识别服务后转为正文";
      }

      if (slot.dataset.placeholderState !== nextState) {
        slot.dataset.placeholderState = nextState;
      }
      if (slot.dataset.stateLabel !== nextLabel) {
        slot.dataset.stateLabel = nextLabel;
        slot.setAttribute("aria-label", nextLabel);
      }
    }
  }

  article.addEventListener("click", async (event) => {
    const phBtn = event.target.closest("[data-placeholder-action]");
    if (phBtn) {
      event.preventDefault();
      if (phBtn.dataset.placeholderAction === "enable") {
        engineSettings?.open();
      } else if (phBtn.dataset.placeholderAction === "retry") {
        const page = Number(phBtn.dataset.page);
        if (!page) return;
        phBtn.disabled = true;
        try {
          const response = await post("/reparse", { chapter_slug: slug, page, action: "retry" });
          const result = await response.json().catch(() => ({}));
          if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "无法重试识别");
          if (result.reload) {
            save(true);
            location.reload();
          } else {
            toast(`已安排重试第 ${page} 页`);
          }
        } catch (error) {
          toast(error.message || "无法重试识别");
        } finally {
          phBtn.disabled = false;
        }
      }
      return;
    }

    const reparseBtn = event.target.closest("[data-reparse-page]");
    if (reparseBtn) {
      event.preventDefault();
      const page = Number(reparseBtn.dataset.reparsePage);
      if (!page) return;
      reparseBtn.disabled = true;
      try {
        const response = await post("/reparse", { chapter_slug: slug, page, action: "retry" });
        const result = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "无法重新识别");
        if (result.reload) {
          save(true);
          location.reload();
        } else {
          toast(`已安排重新识别第 ${page} 页`);
        }
      } catch (error) {
        toast(error.message || "无法重新识别");
      } finally {
        reparseBtn.disabled = false;
      }
    }
  });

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
      const {
        pages = {},
        language,
        engine_error: engineError,
        engine_enabled: enabled,
        login_required: loginRequired,
        doc_engine: docEngine,
        engine_label: engineLabel,
      } = JSON.parse(event.data);
      lastEngineEnabled = Boolean(enabled);
      if (loginRequired) {
        paused = true;
        reconnect(0);
        noticeFor("当前会话已结束。", "登录", () => location.assign("/login"));
        return;
      }
      if (language && !document.documentElement.lang) document.documentElement.lang = language;

      const states = Object.values(pages);
      const parsingCount = states.filter((s) => s === "parsing").length;
      const queuedCount = states.filter((s) => s === "queued").length;
      const failedCount = states.filter((s) => s === "transient_failed" || s === "fatal_failed").length;
      const remainingPages = stages().filter((s) => s.dataset.slot?.endsWith(":full")).length;

      readerActions?.updateContext({
        remainingPages,
        failedPages: failedCount,
        ...(docEngine ? { docEngine } : {}),
        ...(engineLabel ? { docEngineLabel: engineLabel } : {}),
      });

      updatePlaceholders(pages, Boolean(enabled));

      const transient = states.includes("transient_failed") &&
        !states.includes("engine_settings_changed") && !states.includes("engine_unavailable");
      if (engineError || transient) {
        const kind = engineError ? "engine_config_error" : "transient_failed";
        const failed = Object.keys(pages).filter((page) => pages[page] === kind);
        const retry = async () => {
          noticeActionBtn.disabled = true;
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
            if (noticeActionBtn.onclick === retry) {
              noticeFor("无法重试识别，请检查服务设置。", "重试", retry, true);
            }
          } finally {
            noticeActionBtn.disabled = false;
          }
        };
        noticeFor(engineError || "网络或服务繁忙，自动重试已结束。", "重试", retry, !!engineError);
        setCapsule("error", engineError ? "服务需要检查" : "识别失败", () => {
          if (engineError) engineSettings?.open();
          else retry();
        });
      } else if (states.includes("engine_settings_changed")) {
        noticeFor("识别服务设置已更改，请重新提交待处理的识别任务。", "服务设置",
          () => engineSettings?.open());
        setCapsule("warn", "待重新提交", () => engineSettings?.open());
      } else if (states.includes("engine_unavailable")) {
        noticeFor("识别服务不可用，请检查服务设置或安装对应依赖。", "", null, true);
        setCapsule("error", "服务不可用", () => engineSettings?.open());
      } else if (states.includes("fatal_failed")) {
        noticeFor("重试失败，已保留上次的识别结果。");
        setCapsule("warn", "部分页失败", () => document.querySelector("#reader-menu-toggle")?.click());
      } else if (!enabled && stages().length) {
        noticeFor("开启识别服务后可自动转为可复制、可翻译的正文。", "", null, true);
        setCapsule("warn", "未开启服务", () => engineSettings?.open());
      } else {
        noticeFor("");
        if (parsingCount > 0 || queuedCount > 0) {
          const totalActive = parsingCount + queuedCount;
          setCapsule("busy", parsingCount > 0 ? `识别中 ${totalActive}` : `排队中 ${totalActive}`, () => {
            document.querySelector("#reader-menu-toggle")?.click();
          });
        } else {
          setCapsule("", "");
        }
      }
    });
    source.addEventListener("invalidate", () => {
      paused = true;
      reconnect(0);
      noticeFor("识别结果已更新，点击刷新本章", "刷新", () => location.reload());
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
  const prefs = startPrefs();
  if (reader.dataset.doc) {
    const [{ createLayout }, { startCompare }] = await Promise.all([
      import("./reader_layout.mjs"), import("./reader_compare.mjs"),
    ]);
    const layout = createLayout(reader);
    const toc = startToc(reader, layout);
    compare = startCompare(reader, layout);
    layout.start(toc, compare);
    startReader(reader, toc.spy, correctFragment, prefs);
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
