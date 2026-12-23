function formatCost(pages, pricePer1k, priceLabel) {
  if (!pages || pages <= 0) return "";
  if (typeof pricePer1k === "number" && pricePer1k > 0) {
    const cost = (pages / 1000) * pricePer1k;
    if (cost < 0.01) return "约 ¥" + cost.toFixed(4).replace(/0+$/, "").replace(/\.$/, "");
    return "约 ¥" + cost.toFixed(2);
  }
  if (priceLabel === "免费" || pricePer1k === 0) return "免费";
  return "";
}

function positionPopover(popover, trigger) {
  const rect = trigger.getBoundingClientRect();
  const width = popover.offsetWidth || 260;
  const left = Math.max(8, Math.min(rect.right - width, innerWidth - width - 8));
  const maxTop = Math.max(8, innerHeight - (popover.offsetHeight || 200) - 8);
  popover.style.left = left + "px";
  popover.style.top = Math.min(maxTop, rect.bottom + 6) + "px";
}

function isEditableTarget(target) {
  return !(target instanceof Element) ||
    target.isContentEditable ||
    Boolean(target.closest("input,textarea,select,[role=textbox]"));
}

export function startReaderActions({
  doc,
  slug,
  base,
  meta,
  getCurrentPage,
  saveProgress,
  openEngineSettings,
  openPrefs,
  correctFragment,
  toast,
  onEngineChanged,
}) {
  const menuTrigger = document.querySelector("#reader-menu-toggle");
  const menu = document.querySelector("#reader-menu-popover");
  const menuItems = document.querySelector("#reader-menu-items");
  const jumpDialog = document.querySelector("#jump-dialog");
  const jumpTrigger = document.querySelector("#current-page");
  const jumpForm = document.querySelector("#jump-form");
  const jumpResults = document.querySelector("#jump-results");
  const shortcutsDialog = document.querySelector("#shortcuts-dialog");
  const taskDialog = document.querySelector("#task-confirm-dialog");
  const taskTitle = taskDialog?.querySelector("#task-confirm-title");
  const taskBody = taskDialog?.querySelector("#task-confirm-body");
  const taskSelectWrap = taskDialog?.querySelector("#task-confirm-engine-wrap");
  const taskSelect = taskDialog?.querySelector("#task-confirm-engine");
  const taskMeta = taskDialog?.querySelector("#task-confirm-meta");
  const taskWarning = taskDialog?.querySelector("#task-confirm-warning");
  const taskStatus = taskDialog?.querySelector("#task-confirm-status");
  const taskSubmit = taskDialog?.querySelector("#task-confirm-submit");

  let state = {
    docEngine: meta.doc_engine || "",
    docEngineLabel: meta.doc_engine_label || "",
    docEnginePricePer1k: meta.doc_engine_price_per_1k ?? null,
    docEnginePriceLabel: meta.doc_engine_price_label || "",
    providers: Array.isArray(meta.engine_providers) ? meta.engine_providers : [],
    totalPages: meta.chapter_stats?.total_pages ?? 0,
    parsedPages: meta.chapter_stats?.parsed_pages ?? 0,
    remainingPages: meta.chapter_stats?.remaining_pages ?? 0,
    failedPages: meta.chapter_stats?.failed_pages ?? 0,
  };

  let pendingConfirm = null;

  async function post(path, data) {
    const response = await fetch(base + path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(typeof result.detail === "string" ? result.detail : "请求失败");
    }
    return result;
  }

  function availableProviders() {
    return state.providers.filter((p) => p.available);
  }

  function providerById(id) {
    return state.providers.find((p) => p.id === id);
  }

  function closeMenu() {
    if (menu?.matches(":popover-open")) menu.hidePopover();
  }

  function notify(msg) {
    if (toast) toast(msg);
  }

  async function runReparse(payload, successLabel) {
    try {
      const result = await post("/reparse", { chapter_slug: slug, ...payload });
      if (result.reload) {
        saveProgress?.(true);
        location.reload();
        return;
      }
      if (result.queued > 0) {
        notify(successLabel ? successLabel(result.queued) : `已安排 ${result.queued} 页识别`);
      } else {
        notify("没有需要识别的页面");
      }
    } catch (error) {
      notify(error.message || "无法提交识别任务");
    }
  }

  function openTaskDialog({ title, body, warning, submitLabel, showEngineSelect, targetEngine, metaBuilder, onConfirm }) {
    if (!taskDialog) return;
    const avail = availableProviders();
    taskTitle.textContent = title;
    taskBody.textContent = body;
    taskWarning.textContent = warning || "";
    taskWarning.hidden = !warning;
    taskStatus.textContent = "";
    taskSubmit.textContent = submitLabel || "确认";
    taskSubmit.disabled = false;

    if (showEngineSelect) {
      taskSelectWrap.hidden = false;
      taskSelect.replaceChildren();
      for (const p of avail) {
        const opt = document.createElement("option");
        opt.value = p.id;
        const costHint = p.price_label ? `（${p.price_label}）` : "";
        opt.textContent = `${p.label}${costHint}${p.id === state.docEngine ? " · 当前" : ""}`;
        taskSelect.append(opt);
      }
      const preferred = targetEngine || avail.find((p) => p.id !== state.docEngine)?.id || avail[0]?.id || "";
      taskSelect.value = preferred;
      const syncMeta = () => {
        const selected = providerById(taskSelect.value);
        taskMeta.textContent = metaBuilder ? metaBuilder(selected) : "";
        taskMeta.hidden = !taskMeta.textContent;
      };
      taskSelect.onchange = syncMeta;
      syncMeta();
    } else {
      taskSelectWrap.hidden = true;
      taskMeta.textContent = metaBuilder ? metaBuilder(providerById(state.docEngine)) : "";
      taskMeta.hidden = !taskMeta.textContent;
    }

    pendingConfirm = { onConfirm };
    taskDialog.showModal();
  }

  taskSubmit?.addEventListener("click", async () => {
    if (!pendingConfirm) return;
    taskSubmit.disabled = true;
    taskStatus.textContent = "";
    try {
      const selectedEngine = taskSelectWrap.hidden ? null : taskSelect.value;
      const done = await pendingConfirm.onConfirm(selectedEngine);
      if (done !== false) taskDialog.close();
    } catch (error) {
      taskStatus.textContent = error.message || "操作失败";
    } finally {
      taskSubmit.disabled = false;
    }
  });

  function addMenuItem({ label, metaText, danger = false, onClick, href }) {
    const el = document.createElement(href ? "a" : "button");
    if (href) {
      el.href = href;
    } else {
      el.type = "button";
    }
    el.className = "ui-menu-item" + (danger ? " ui-menu-item-danger" : "");
    el.setAttribute("role", "menuitem");
    const labelWrap = document.createElement("span");
    labelWrap.className = "ui-menu-item-label";
    const titleSpan = document.createElement("span");
    titleSpan.textContent = label;
    labelWrap.append(titleSpan);
    if (metaText) {
      const metaSpan = document.createElement("span");
      metaSpan.className = "ui-menu-item-meta";
      metaSpan.textContent = metaText;
      labelWrap.append(metaSpan);
    }
    el.append(labelWrap);
    if (onClick) {
      el.addEventListener("click", () => {
        closeMenu();
        onClick();
      });
    } else if (href) {
      el.addEventListener("click", closeMenu);
    }
    menuItems.append(el);
  }

  function addMenuSep() {
    const hr = document.createElement("hr");
    hr.className = "ui-menu-sep";
    hr.setAttribute("role", "separator");
    menuItems.append(hr);
  }

  function renderMenu() {
    if (!menuItems) return;
    menuItems.replaceChildren();
    const page = getCurrentPage() ?? meta.start_page;
    const avail = availableProviders();
    const canSwitch = avail.length >= 2;

    // Narrow screen quick navigation & appearance shortcuts
    if (matchMedia("(max-width: 640px)").matches) {
      addMenuItem({ label: "← 返回书架", href: "/" });
      if (meta.chapter_count > 1) {
        addMenuItem({ label: "全书目录", href: "/read/" + doc });
      }
      addMenuItem({ label: "外观设置 (Aa)", onClick: () => openPrefs?.(menuTrigger) });
      addMenuSep();
    }

    // 1. Reparse current page
    addMenuItem({
      label: `重新识别当前页（第 ${page} 页）`,
      metaText: "若本页已转好，将刷新本章",
      onClick: () => runReparse({ page, action: "retry" }, () => `已安排重新识别第 ${page} 页`),
    });

    // 2. Switch engine for current page
    if (canSwitch) {
      addMenuItem({
        label: `换个服务重新识别第 ${page} 页…`,
        metaText: "仅重转当前页，将刷新本章",
        onClick: () => openTaskDialog({
          title: `换个服务重新识别第 ${page} 页`,
          body: "只重新识别当前页，其他页面保持不变。",
          warning: "将刷新本章，浏览器翻译需重新运行。",
          submitLabel: "重新识别本页",
          showEngineSelect: true,
          metaBuilder: (p) => {
            if (!p) return "";
            const est = formatCost(1, p.price_per_1k_pages, p.price_label);
            return est ? `费用估算：${est}${p.price_label ? "（" + p.price_label + "）" : ""}` : (p.price_label || "");
          },
          onConfirm: async (engine) => {
            if (!engine) return false;
            await runReparse({ page, action: "switch", engine }, () => `已安排重新识别第 ${page} 页`);
          },
        }),
      });
    }

    // 3. Parse remaining K pages
    if (state.remainingPages > 0) {
      const k = state.remainingPages;
      if (k > 20) {
        const est10 = formatCost(10, state.docEnginePricePer1k, state.docEnginePriceLabel);
        const estAll = formatCost(k, state.docEnginePricePer1k, state.docEnginePriceLabel);
        addMenuItem({
          label: "识别接下来 10 页",
          metaText: est10 ? `约 10 页 · ${est10}` : "按当前阅读服务继续识别",
          onClick: () => runReparse({ action: "remaining", limit: 10 }, (n) => `已安排 ${n} 页识别`),
        });
        addMenuItem({
          label: `识别本章全部剩余 ${k} 页`,
          metaText: estAll ? `约 ${k} 页 · ${estAll}` : "按当前阅读服务继续识别",
          onClick: () => runReparse({ action: "remaining", limit: k }, (n) => `已安排 ${n} 页识别`),
        });
      } else {
        const est = formatCost(k, state.docEnginePricePer1k, state.docEnginePriceLabel);
        addMenuItem({
          label: `识别本章剩余 ${k} 页`,
          metaText: est ? `${state.docEngineLabel || "当前服务"} · ${est}` : (state.docEngineLabel || ""),
          onClick: () => runReparse({ action: "remaining", limit: k }, (n) => `已安排 ${n} 页识别`),
        });
      }
    }

    // 4. Retry F failed pages
    if (state.failedPages > 0) {
      const f = state.failedPages;
      addMenuItem({
        label: `重试 ${f} 个失败页面`,
        metaText: "仅重试失败页，不影响已成功页面",
        onClick: () => runReparse({ action: "retry" }, (n) => `已安排重试 ${n} 页`),
      });
    }

    // 5. Switch engine for whole chapter (confirmation with exact count, cost, reload warning)
    if (canSwitch) {
      addMenuItem({
        label: "换个服务重新识别整章…",
        metaText: `共 ${state.totalPages} 页 · 需确认`,
        onClick: () => openTaskDialog({
          title: "换个服务重新识别整章",
          body: `将对本章全部 ${state.totalPages} 页重新排队识别。`,
          warning: "将刷新本章，浏览器翻译需重新运行。",
          submitLabel: `重新识别 ${state.totalPages} 页`,
          showEngineSelect: true,
          metaBuilder: (p) => {
            if (!p) return "";
            const est = formatCost(state.totalPages, p.price_per_1k_pages, p.price_label);
            const parts = [`影响范围：${state.totalPages} 页`];
            if (est) parts.push(`预估费用：${est}`);
            else if (p.price_label) parts.push(p.price_label);
            if (p.data_use) parts.push(p.data_use);
            return parts.join(" · ");
          },
          onConfirm: async (engine) => {
            if (!engine) return false;
            if (engine === state.docEngine) {
              notify("所选服务与当前服务相同，无需重新识别");
              return true;
            }
            const result = await post("/reparse", {
              chapter_slug: slug,
              action: "switch",
              engine,
              limit: state.totalPages,
            });
            if (result.reload) {
              saveProgress?.(true);
              location.reload();
              return true;
            }
            notify(result.queued ? `已安排 ${result.queued} 页识别` : "没有需要重新识别的页面");
          },
        }),
      });

      // 6. Switch book's engine for future pages (POST /api/docs/{id}/engine)
      addMenuItem({
        label: "本书后续改用其他服务…",
        metaText: "已转好的页面不受影响",
        onClick: () => openTaskDialog({
          title: "本书后续改用其他服务",
          body: "只影响本书尚未转为正文的页面，已转好的页面完整保留且不会刷新本章。",
          warning: "",
          submitLabel: "切换后续服务",
          showEngineSelect: true,
          metaBuilder: (p) => {
            if (!p) return "";
            const bits = ["已转好的页面不受影响"];
            if (p.price_label) bits.push(p.price_label);
            return bits.join(" · ");
          },
          onConfirm: async (engine) => {
            if (!engine) return false;
            const result = await post("/engine", { engine });
            state.docEngine = result.engine || result.active_engine || engine;
            state.docEngineLabel = result.label || providerById(engine)?.label || engine;
            const p = providerById(state.docEngine);
            state.docEnginePricePer1k = p?.price_per_1k_pages ?? null;
            state.docEnginePriceLabel = p?.price_label || "";
            notify(`已切换为 ${state.docEngineLabel}（保留 ${result.preserved_pages ?? 0} 页已有正文）`);
            onEngineChanged?.(result);
          },
        }),
      });
    }

    addMenuSep();
    addMenuItem({
      label: "识别服务设置…",
      onClick: () => openEngineSettings?.(),
    });
    addMenuItem({
      label: "键盘快捷键",
      metaText: "?",
      onClick: () => shortcutsDialog?.showModal(),
    });
  }

  if (menuTrigger && menu) {
    menuTrigger.addEventListener("click", () => {
      if (menu.matches(":popover-open")) {
        menu.hidePopover();
      } else {
        renderMenu();
        menu.showPopover();
        positionPopover(menu, menuTrigger);
      }
    });
    menu.addEventListener("beforetoggle", (event) => {
      menuTrigger.setAttribute("aria-expanded", String(event.newState === "open"));
    });
  }

  // Page jump (kind=auto)
  function openJump() {
    if (!jumpDialog) return;
    jumpResults.replaceChildren();
    jumpDialog.showModal();
    const input = jumpForm?.querySelector('input[name="q"]');
    if (input) {
      input.select();
      input.focus();
    }
  }

  jumpTrigger?.addEventListener("click", openJump);

  jumpForm?.addEventListener("submit", async (event) => {
    event.preventDefault();
    jumpResults.replaceChildren();
    const q = new FormData(event.target).get("q")?.toString().trim();
    if (!q) return;
    try {
      const params = new URLSearchParams({ q, kind: "auto" });
      const res = await fetch(base + "/resolve-page?" + params);
      if (!res.ok) throw new Error();
      const candidates = await res.json();
      if (candidates.length === 1) {
        jumpDialog.close();
        location.assign(candidates[0].url);
        requestAnimationFrame(() => correctFragment?.());
      } else if (!candidates.length) {
        const li = document.createElement("li");
        li.className = "jump-empty";
        li.textContent = "没有匹配的页码";
        jumpResults.append(li);
      } else {
        for (const match of candidates) {
          const li = document.createElement("li");
          const a = document.createElement("a");
          a.href = match.url;
          a.className = "jump-result-item";
          const primary = match.label && match.label !== String(match.page)
            ? `书中第 ${match.label} 页（PDF 第 ${match.page} 页）`
            : `PDF 第 ${match.page} 页`;
          a.textContent = `${primary} · ${match.chapter_title}`;
          a.addEventListener("click", () => jumpDialog.close());
          li.append(a);
          jumpResults.append(li);
        }
      }
    } catch {
      const li = document.createElement("li");
      li.className = "jump-empty";
      li.textContent = "无法查询页码";
      jumpResults.append(li);
    }
  });

  // Global keyboard shortcuts: G (jump) and ? (shortcuts help)
  const shortcutToggle = document.querySelector("#rail-shortcut");
  document.addEventListener("keydown", (event) => {
    if (event.defaultPrevented || event.repeat || event.isComposing ||
        event.metaKey || event.altKey || event.ctrlKey ||
        isEditableTarget(event.target) ||
        document.querySelector("dialog[open]")) return;

    if (event.key === "?") {
      event.preventDefault();
      shortcutsDialog?.showModal();
      return;
    }
    if (event.code === "KeyG" && !event.shiftKey && (!shortcutToggle || shortcutToggle.checked)) {
      event.preventDefault();
      openJump();
    }
  });

  function updateContext(patch = {}) {
    state = { ...state, ...patch };
  }

  return {
    openJump,
    openShortcuts: () => shortcutsDialog?.showModal(),
    updateContext,
  };
}
