// Unified "识别服务" card dialog shared by Library Shelf and Reader Workbench.
// Zero-framework ES module; never touches reader <article> content.

const PREFERRED_PROVIDER_ORDER = ["oxr-api", "deepseek-ocr"];

const ERROR_MESSAGES = {
  ok: "连接成功，服务可正常使用。",
  auth_invalid: "密钥无效或没有权限，请核对后重新填写。",
  insufficient_balance: "账户余额不足，请充值后再试。",
  rate_limited: "请求过于频繁或免费服务正在排队，请稍后再试。",
  network_error: "无法连接到服务地址，请检查网络或自定义地址是否正确。",
  invalid_response: "服务返回了无法识别的内容，请确认服务地址是否正确。",
  invalid_endpoint: "服务地址无效或不安全，请检查后重试。",
};

const STATE_BADGES = {
  default: { text: "● 新书默认使用", className: "badge badge-default", button: "管理" },
  ready: { text: "✓ 已就绪", className: "badge badge-ready", button: "管理" },
  error: { text: "⚠ 需要检查", className: "badge badge-error", button: "修复设置" },
  needs_setup: { text: "待完成设置", className: "badge badge-warn", button: "继续设置" },
  disabled: { text: "未开启", className: "badge badge-disabled", button: "开启" },
};

let activeController = null;

export function formatEngineError(reason, fallbackMessage = "") {
  if (reason && ERROR_MESSAGES[reason]) return ERROR_MESSAGES[reason];
  if (typeof fallbackMessage === "string" && fallbackMessage.trim()) {
    const raw = fallbackMessage.trim();
    if (/401|403|unauthor|forbidden|api[_\s-]?key/i.test(raw)) return ERROR_MESSAGES.auth_invalid;
    if (/402|insufficient|balance|quota/i.test(raw)) return ERROR_MESSAGES.insufficient_balance;
    if (/429|rate\s*limit|too many/i.test(raw)) return ERROR_MESSAGES.rate_limited;
    if (/transport|timeout|connect|dns|ssl|tls|network/i.test(raw)) return ERROR_MESSAGES.network_error;
    return raw;
  }
  return "操作失败，请稍后重试。";
}

export function estimatePagesCost(provider, pageCount) {
  const rate = Number(provider?.price_per_1k_pages);
  const pages = Number(pageCount);
  if (!Number.isFinite(rate) || rate <= 0 || !Number.isFinite(pages) || pages <= 0) return null;
  const cost = (rate * pages) / 1000;
  if (cost < 0.01) return `约 ¥${(Math.round(cost * 10000) / 10000).toFixed(4)}`;
  const rounded = Math.round((cost + Number.EPSILON) * 100) / 100;
  return `约 ¥${rounded.toFixed(2)}`;
}

export function sortProviders(providers = []) {
  return [...providers].sort((a, b) => {
    const ia = PREFERRED_PROVIDER_ORDER.indexOf(a.id);
    const ib = PREFERRED_PROVIDER_ORDER.indexOf(b.id);
    if (ia !== -1 || ib !== -1) {
      if (ia === -1) return 1;
      if (ib === -1) return -1;
      return ia - ib;
    }
    return String(a.id).localeCompare(String(b.id));
  });
}

function safeOrigin(url) {
  try {
    return new URL(url).origin;
  } catch {
    return "";
  }
}

function safeHost(url) {
  try {
    return new URL(url).host || url;
  } catch {
    return url || "未填写";
  }
}

export function resolveProviderState(provider, config) {
  if (provider?.state && STATE_BADGES[provider.state]) return provider.state;
  const saved = provider?.settings || {};
  if (provider?.error) return "error";
  if (provider?.available) {
    return config?.default_engine === provider.id ? "default" : "ready";
  }
  if (saved.enabled) return "needs_setup";
  return "disabled";
}

function isAnyEngineAvailable(config) {
  if (!config) return false;
  if (config.local_engines && Object.keys(config.local_engines).length > 0) return true;
  return (config.providers || []).some(p => Boolean(p.available));
}

function isDefaultAvailable(config) {
  if (!config || !config.default_engine) return false;
  if (config.local_engines && Object.hasOwn(config.local_engines, config.default_engine)) return true;
  return (config.providers || []).some(p => p.id === config.default_engine && p.available);
}

export function displayProviderName(provider) {
  if (!provider) return "";
  if (typeof provider === "string") {
    return provider === "oxr-api" ? "免费云端识别 (OXR)" : provider;
  }
  if (provider.display_label) return provider.display_label;
  if (provider.id === "oxr-api") return "免费云端识别 (OXR)";
  return provider.label || provider.id || "";
}

function capsuleValueForEngine(id, fallbackLabel) {
  if (id === "oxr-api") return "免费版";
  if (id === "deepseek-ocr") return "DeepSeek";
  if (id && id.startsWith("docling")) return "本地 Docling";
  return String(fallbackLabel || id || "")
    .replace(/^识别服务[：:]\s*/, "")
    .replace(/\s*OCR$/i, "")
    .replace(/\s*API$/i, "")
    .trim();
}

export function computeServiceStatus(config) {
  if (!config) {
    return {
      state: "disabled",
      prefix: "",
      valueLabel: "开启识别服务",
      label: "开启识别服务",
      shortLabel: "开启识别服务",
      icon: "⚠",
      detail: "开启后可将 PDF 页面转为可复制、可翻译的正文",
      defaultId: "",
      defaultLabel: "",
      hasError: false,
      hasAvailable: false,
    };
  }
  if (config.engine_status && typeof config.engine_status === "object") {
    const es = config.engine_status;
    const state = STATE_BADGES[es.state] ? es.state : (es.has_error ? "error" : (es.has_available ? "default" : "disabled"));
    if (state === "error") {
      return {
        state,
        prefix: "",
        valueLabel: "识别服务异常",
        label: "识别服务异常",
        shortLabel: "服务异常",
        icon: "⚠",
        detail: "识别服务状态异常，点击修复设置",
        defaultId: es.id || config.default_engine || "",
        defaultLabel: es.label || es.short_label || "",
        hasError: true,
        hasAvailable: Boolean(es.has_available),
      };
    }
    if (state === "disabled") {
      return {
        state,
        prefix: "",
        valueLabel: "开启识别服务",
        label: "开启识别服务",
        shortLabel: "开启识别服务",
        icon: "⚠",
        detail: "开启后可将 PDF 页面转为正文",
        defaultId: "",
        defaultLabel: "",
        hasError: false,
        hasAvailable: false,
      };
    }
    if (state === "needs_setup") {
      return {
        state,
        prefix: "",
        valueLabel: "待完成服务设置",
        label: "待完成服务设置",
        shortLabel: "待完成设置",
        icon: "⚠",
        detail: "有识别服务尚未完成设置",
        defaultId: es.id || "",
        defaultLabel: es.label || "",
        hasError: false,
        hasAvailable: false,
      };
    }
    const id = es.id || config.default_engine || "";
    const valueLabel = capsuleValueForEngine(id, es.short_label || es.label || labelForEngine(config, id));
    const displayLabel = es.label || displayProviderName(id);
    return {
      state,
      prefix: "识别服务：",
      valueLabel,
      label: `识别服务：${valueLabel}`,
      shortLabel: valueLabel,
      icon: "",
      detail: `当前默认识别服务：${displayLabel}`,
      defaultId: id,
      defaultLabel: displayLabel,
      hasError: Boolean(es.has_error),
      hasAvailable: Boolean(es.has_available),
    };
  }
  const providers = sortProviders(config.providers || []);
  const localEngines = config.local_engines || {};
  const errorProvider = providers.find(p => resolveProviderState(p, config) === "error");
  if (errorProvider) {
    return {
      state: "error",
      prefix: "",
      valueLabel: "识别服务异常",
      label: "识别服务异常",
      shortLabel: "服务异常",
      icon: "⚠",
      detail: `${displayProviderName(errorProvider)} 状态异常，点击修复设置`,
      defaultId: config.default_engine || "",
      defaultLabel: displayProviderName(errorProvider),
      hasError: true,
      hasAvailable: isAnyEngineAvailable(config),
    };
  }
  const defaultId = config.default_engine || "";
  if (defaultId && Object.hasOwn(localEngines, defaultId)) {
    const name = localEngines[defaultId];
    const valueLabel = capsuleValueForEngine(defaultId, name);
    return {
      state: "default",
      prefix: "识别服务：",
      valueLabel,
      label: `识别服务：${valueLabel}`,
      shortLabel: valueLabel,
      icon: "",
      detail: "在本机运行，页面不外发",
      defaultId,
      defaultLabel: name,
      hasError: false,
      hasAvailable: true,
    };
  }
  const defaultProvider = providers.find(p => p.id === defaultId && p.available);
  if (defaultProvider) {
    const valueLabel = capsuleValueForEngine(defaultProvider.id, defaultProvider.label);
    return {
      state: "default",
      prefix: "识别服务：",
      valueLabel,
      label: `识别服务：${valueLabel}`,
      shortLabel: valueLabel,
      icon: "",
      detail: `当前新书默认识别服务：${displayProviderName(defaultProvider)}`,
      defaultId,
      defaultLabel: displayProviderName(defaultProvider),
      hasError: false,
      hasAvailable: true,
    };
  }
  const firstReady = providers.find(p => p.available);
  if (firstReady) {
    const valueLabel = capsuleValueForEngine(firstReady.id, firstReady.label);
    return {
      state: "ready",
      prefix: "识别服务：",
      valueLabel,
      label: `识别服务：${valueLabel}`,
      shortLabel: valueLabel,
      icon: "",
      detail: `当前可用识别服务：${displayProviderName(firstReady)}`,
      defaultId: firstReady.id,
      defaultLabel: displayProviderName(firstReady),
      hasError: false,
      hasAvailable: true,
    };
  }
  const needsSetup = providers.some(p => resolveProviderState(p, config) === "needs_setup");
  return {
    state: needsSetup ? "needs_setup" : "disabled",
    prefix: "",
    valueLabel: needsSetup ? "待完成服务设置" : "开启识别服务",
    label: needsSetup ? "待完成服务设置" : "开启识别服务",
    shortLabel: needsSetup ? "待完成设置" : "开启识别服务",
    icon: "⚠",
    detail: needsSetup ? "有识别服务尚未完成设置" : "开启后可将 PDF 页面转为正文",
    defaultId: "",
    defaultLabel: "",
    hasError: false,
    hasAvailable: false,
  };
}

export function updateStatusCapsule(el, statusOrConfig) {
  if (!el) return null;
  const status = statusOrConfig && "hasAvailable" in statusOrConfig
    ? statusOrConfig
    : computeServiceStatus(statusOrConfig);
  el.dataset.state = status.state;
  const dot = el.querySelector?.(".status-dot");
  const prefixEl = el.querySelector?.(".status-prefix");
  const labelEl = el.querySelector?.(".status-label");
  const iconPrefix = status.icon ? `${status.icon} ` : "";
  if (prefixEl && labelEl) {
    const hasPrefix = Boolean(status.prefix && !status.icon);
    prefixEl.textContent = hasPrefix ? status.prefix : "";
    prefixEl.hidden = !hasPrefix;
    labelEl.textContent = `${iconPrefix}${status.valueLabel || status.label}`;
  } else if (labelEl) {
    labelEl.textContent = `${iconPrefix}${status.label}`;
  } else {
    el.textContent = `${iconPrefix}${status.label}`;
  }
  if (dot) dot.hidden = Boolean(status.icon);
  if (status.detail && el.setAttribute) el.setAttribute("title", status.detail);
  return status;
}

function isOriginChanged(provider, draft) {
  const savedUrl = provider?.settings?.base_url || provider?.default_base_url || "";
  if (!draft.base_url.trim()) return false;
  const savedOrigin = safeOrigin(savedUrl);
  const draftOrigin = safeOrigin(draft.base_url);
  if (!savedOrigin || !draftOrigin) return draft.base_url.trim() !== savedUrl.trim();
  return savedOrigin !== draftOrigin;
}

function isDraftDirty(provider, draft) {
  const saved = provider?.settings || {};
  const savedConcurrency = Number(saved.max_concurrency ?? provider?.default_concurrency ?? 2);
  const savedBg = Boolean(saved.allow_background_p2);
  const savedUrl = saved.base_url || provider?.default_base_url || "";
  return Boolean(
    draft.api_key.trim() ||
    draft.base_url.trim() !== savedUrl.trim() ||
    Number(draft.max_concurrency) !== savedConcurrency ||
    Boolean(draft.allow_background_p2) !== savedBg
  );
}

function buildElement(doc, tag, attrs = {}, children = []) {
  const el = doc.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "className") el.className = value;
    else if (key === "textContent") el.textContent = value;
    else if (key === "dataset") Object.assign(el.dataset, value);
    else if (key === "hidden") el.hidden = Boolean(value);
    else if (key === "checked") el.checked = Boolean(value);
    else if (key === "disabled") el.disabled = Boolean(value);
    else if (key === "open") el.open = Boolean(value);
    else if (key === "required") el.required = Boolean(value);
    else if (key === "value") el.value = String(value);
    else el.setAttribute?.(key, String(value));
  }
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    el.appendChild(typeof child === "string" ? doc.createTextNode(child) : child);
  }
  return el;
}

function providerSummaryText(provider) {
  if (typeof provider.summary === "string" && provider.summary.trim()) {
    return provider.summary.trim();
  }
  const parts = [];
  if (provider.price_label) parts.push(provider.price_label);
  else if (provider.id === "oxr-api") parts.push("免费 · 无需密钥 · 高峰期可能排队");
  else if (provider.id === "deepseek-ocr") parts.push("按页计费 · 每千页 ¥1.5 · 需 API 密钥");
  if (provider.id !== "oxr-api" && provider.data_use) parts.push(provider.data_use);
  else if (provider.id !== "oxr-api" && provider.privacy_summary) {
    parts.push(provider.privacy_summary);
  }
  return parts.join(" · ");
}

function providerDataWarning(provider) {
  if (provider.id === "oxr-api") {
    return provider.data_use || "服务方可能将发送的页面用于改进模型";
  }
  if (provider.data_use && /改进模型|训练/.test(provider.data_use)) {
    return provider.data_use;
  }
  return "";
}

function providerCostLine(provider) {
  if (provider.id === "oxr-api") {
    return "免费，无需密钥。服务方可能将发送的页面用于改进模型。";
  }
  const rate = Number(provider.price_per_1k_pages);
  if (Number.isFinite(rate) && rate > 0) {
    const est = estimatePagesCost(provider, 1000);
    const label = provider.price_label || `每千页 ¥${rate}`;
    return est ? `${label}，1000 页教材全本${est}。${provider.data_use || ""}`.trim() : label;
  }
  if (provider.price_label) {
    return `${provider.price_label}${provider.data_use ? ` · ${provider.data_use}` : ""}`;
  }
  return provider.privacy_summary || "请确认后再发送页面图片。";
}

function createDraft(provider) {
  const saved = provider?.settings || {};
  return {
    api_key: "",
    base_url: saved.base_url || provider?.default_base_url || "",
    max_concurrency: Number(saved.max_concurrency ?? provider?.default_concurrency ?? 2),
    allow_background_p2: Boolean(saved.allow_background_p2),
    changingKey: false,
    originWasDifferent: false,
    advancedOpen: false,
    inlineError: "",
  };
}

function countOtherBooks(config, targetEngine) {
  if (!config) return { count: 0, docIds: [] };
  if (config.doc_engine_summary && typeof config.doc_engine_summary.mismatched === "number") {
    return {
      count: config.doc_engine_summary.mismatched,
      docIds: Array.isArray(config.doc_engine_summary.doc_ids) ? config.doc_engine_summary.doc_ids : [],
      labels: config.doc_engine_summary.mismatched_labels || [],
    };
  }
  if (typeof config.other_books_count === "number") {
    return { count: config.other_books_count, docIds: [], labels: [] };
  }
  const counts = config.doc_engine_counts || config.books_by_engine;
  if (counts && typeof counts === "object") {
    let total = 0;
    for (const [engineId, count] of Object.entries(counts)) {
      const base = String(engineId).split("@", 1)[0];
      if (base && base !== targetEngine) total += Number(count) || 0;
    }
    return { count: total, docIds: [], labels: [] };
  }
  return { count: 0, docIds: [], labels: [] };
}

function labelForEngine(config, engineId) {
  if (!engineId) return "";
  if (config?.local_engines && Object.hasOwn(config.local_engines, engineId)) {
    return config.local_engines[engineId];
  }
  const provider = (config?.providers || []).find(p => p.id === engineId);
  return provider ? displayProviderName(provider) : displayProviderName(engineId);
}

export function initEngineSettings(options = {}) {
  const doc = options.document || globalThis.document;
  const fetchFn = options.fetchImpl || globalThis.fetch;
  const loc = options.location || globalThis.location;
  const dialog = options.dialog || doc.querySelector("#settings");
  if (!dialog) return null;

  const listEl = dialog.querySelector("#engine-card-list");
  const feedbackEl = dialog.querySelector("#engine-dialog-feedback");
  const migrateBanner = dialog.querySelector("#engine-migrate-banner");
  const migrateText = dialog.querySelector("#engine-migrate-text");
  const migrateConfirmBtn = dialog.querySelector("#engine-migrate-confirm");
  const migrateDismissBtn = dialog.querySelector("#engine-migrate-dismiss");
  const statusCapsule = options.statusCapsule !== undefined
    ? options.statusCapsule
    : doc.querySelector("#engine-status-capsule");
  const apiBase = options.apiBase || "";

  let config = null;
  let loading = false;
  let busy = false;
  let loadError = "";
  let expandedId = null;
  let pendingMigrate = null;
  const drafts = new Map();

  function setFeedback(text, tone = "info") {
    if (!feedbackEl) return;
    feedbackEl.textContent = text || "";
    feedbackEl.dataset.tone = text ? tone : "";
  }

  function hideMigrateBanner() {
    pendingMigrate = null;
    if (migrateBanner) migrateBanner.hidden = true;
  }

  function showMigrateBanner(targetId, summary) {
    if (!migrateBanner || !migrateText || !summary?.count) return;
    pendingMigrate = { targetEngine: targetId, docIds: summary.docIds || [] };
    const label = labelForEngine(config, targetId);
    const oldNames = Array.isArray(summary.labels) && summary.labels.length
      ? summary.labels.join("、")
      : "其他识别服务";
    migrateText.textContent =
      `新书默认已设为 ${label}。书架中有 ${summary.count} 本已读过的书仍在使用 ${oldNames}，` +
      `是否让它们后续未转页面也改用 ${label}？（已转好的页面不变）`;
    migrateBanner.hidden = false;
  }

  function syncStatus() {
    const status = computeServiceStatus(config);
    if (statusCapsule) updateStatusCapsule(statusCapsule, status);
    options.onStatusChange?.(status, config);
    return status;
  }

  async function requestJson(path, init) {
    const response = await fetchFn(apiBase + path, init);
    let data = {};
    try {
      data = await response.json();
    } catch { /* non-JSON error body */ }
    if (!response.ok) {
      const msg = typeof data?.detail === "string"
        ? data.detail
        : (data?.message || `请求失败（HTTP ${response.status}）`);
      const err = new Error(formatEngineError(data?.reason, msg));
      err.reason = data?.reason;
      err.status = response.status;
      throw err;
    }
    return data;
  }

  function ensureDraft(provider) {
    if (!drafts.has(provider.id)) drafts.set(provider.id, createDraft(provider));
    return drafts.get(provider.id);
  }

  function resetDraft(provider) {
    drafts.set(provider.id, createDraft(provider));
  }

  function pickDefaultPayloadProvider(targetEngine) {
    if (config.providers?.some(p => p.id === targetEngine)) return targetEngine;
    return config.providers?.[0]?.id || targetEngine;
  }

  function renderLocalCard(id, label) {
    const isDefault = config.default_engine === id;
    const state = isDefault ? "default" : "ready";
    const badge = STATE_BADGES[state];
    const actionBtn = isDefault
      ? null
      : buildElement(doc, "button", {
        type: "button",
        className: "btn-secondary btn-sm",
        disabled: busy,
        textContent: "设为新书默认",
      });
    actionBtn?.addEventListener("click", () => setLocalDefault(id));
    return buildElement(doc, "section", {
      className: "engine-card",
      dataset: { engineId: id, state, kind: "local" },
    }, [
      buildElement(doc, "div", { className: "engine-card-head" }, [
        buildElement(doc, "div", { className: "engine-card-title-row" }, [
          buildElement(doc, "h3", { className: "engine-card-name", textContent: label }),
          buildElement(doc, "span", { className: badge.className, textContent: badge.text }),
        ]),
        actionBtn,
      ]),
      buildElement(doc, "p", {
        className: "engine-card-summary",
        textContent: "在本机运行，页面不外发，无需 API 密钥。",
      }),
    ]);
  }

  function renderProviderCard(provider) {
    const state = resolveProviderState(provider, config);
    const badge = STATE_BADGES[state];
    const expanded = expandedId === provider.id;
    const draft = ensureDraft(provider);
    const saved = provider.settings || {};
    const warning = providerDataWarning(provider);
    const showEnableFlow = !saved.enabled || state === "needs_setup";
    const originChanged = isOriginChanged(provider, draft);

    const toggleBtn = buildElement(doc, "button", {
      type: "button",
      className: expanded
        ? "btn-ghost btn-sm"
        : (state === "disabled" || state === "needs_setup" ? "btn-primary btn-sm" : "btn-secondary btn-sm"),
      disabled: busy,
      "aria-expanded": expanded ? "true" : "false",
      textContent: expanded ? "收起" : badge.button,
    });
    toggleBtn.addEventListener("click", () => {
      if (expandedId === provider.id) {
        expandedId = null;
        resetDraft(provider);
      } else {
        expandedId = provider.id;
        resetDraft(provider);
        setFeedback("");
      }
      render();
    });

    const children = [
      buildElement(doc, "div", { className: "engine-card-head" }, [
        buildElement(doc, "div", { className: "engine-card-title-row" }, [
          buildElement(doc, "h3", { className: "engine-card-name", textContent: displayProviderName(provider) }),
          buildElement(doc, "span", { className: badge.className, textContent: badge.text }),
        ]),
        toggleBtn,
      ]),
      buildElement(doc, "p", {
        className: "engine-card-summary",
        textContent: providerSummaryText(provider),
      }),
    ];

    // Non-collapsible warning on card front (required for OXR data-use disclosure)
    if (warning) {
      children.push(buildElement(doc, "div", {
        className: "engine-card-warning",
        role: "note",
        textContent: `⚠ ${warning}`,
      }));
    }

    if (state === "error" && provider.error) {
      children.push(buildElement(doc, "div", {
        className: "engine-card-error",
        role: "alert",
        textContent: formatEngineError(provider.error_reason, provider.error),
      }));
    }

    if (!expanded && provider.requires_api_key && saved.has_api_key) {
      children.push(buildElement(doc, "div", { className: "engine-card-meta" }, [
        `密钥已保存 ${saved.api_key_tail || "••••"}`,
      ]));
    }

    if (expanded) {
      children.push(showEnableFlow
        ? renderEnablePanel(provider, draft, originChanged)
        : renderManagePanel(provider, draft, originChanged));
    }

    return buildElement(doc, "section", {
      className: "engine-card",
      dataset: {
        engineId: provider.id,
        state,
        kind: "remote",
        expanded: expanded ? "true" : "false",
      },
    }, children);
  }

  function buildScopeRadios(provider, draft) {
    const name = `scope-${provider.id}`;
    const isPaid = Number(provider.price_per_1k_pages) > 0;
    const optNear = buildElement(doc, "input", {
      type: "radio",
      name,
      value: "near",
      checked: !draft.allow_background_p2,
      disabled: busy,
    });
    const optChapter = buildElement(doc, "input", {
      type: "radio",
      name,
      value: "chapter",
      checked: Boolean(draft.allow_background_p2),
      disabled: busy,
    });
    optNear.addEventListener("change", () => {
      if (optNear.checked) {
        draft.allow_background_p2 = false;
        render();
      }
    });
    optChapter.addEventListener("change", () => {
      if (optChapter.checked) {
        draft.allow_background_p2 = true;
        render();
      }
    });
    return buildElement(doc, "div", { className: "ui-field" }, [
      buildElement(doc, "span", { className: "ui-field-label", textContent: "识别范围" }),
      buildElement(doc, "div", { className: "ui-radio-group", role: "radiogroup", "aria-label": "识别范围" }, [
        buildElement(doc, "label", { className: "ui-radio-option" }, [
          optNear,
          buildElement(doc, "span", { className: "ui-radio-text" }, [
            "只识别我读到的附近（推荐）",
            buildElement(doc, "small", { textContent: "当前页、上一页与后续 5 页，省时省额度" }),
          ]),
        ]),
        buildElement(doc, "label", { className: "ui-radio-option" }, [
          optChapter,
          buildElement(doc, "span", { className: "ui-radio-text" }, [
            "空闲时自动识别整章",
            buildElement(doc, "small", {
              textContent: isPaid ? "会增加 API 页数消耗" : "阅读时自动提前转换本章其余页面",
            }),
          ]),
        ]),
      ]),
    ]);
  }

  function buildAdvancedSection(provider, draft, originChanged, { includeScope = false, includeDisable = false } = {}) {
    const urlInput = buildElement(doc, "input", {
      type: "url",
      className: "ui-input",
      value: draft.base_url,
      placeholder: provider.default_base_url,
      disabled: busy,
      "aria-label": "服务地址",
    });
    urlInput.addEventListener("input", () => {
      const nextUrl = urlInput.value;
      const prevDiff = draft.originWasDifferent;
      draft.base_url = nextUrl;
      const nowDiff = isOriginChanged(provider, draft);
      draft.originWasDifferent = nowDiff;
      if (nowDiff && !prevDiff) {
        draft.api_key = "";
        draft.inlineError = "";
      }
      renderPanelDynamicHints(provider, draft);
    });

    const resetUrlBtn = buildElement(doc, "button", {
      type: "button",
      className: "btn-secondary btn-sm",
      disabled: busy,
      textContent: "恢复默认",
    });
    resetUrlBtn.addEventListener("click", () => {
      draft.base_url = provider.default_base_url;
      draft.originWasDifferent = isOriginChanged(provider, draft);
      draft.inlineError = "";
      render();
    });

    const concurrencyLimit = Number(provider.max_concurrency_limit || 12);
    const concInput = buildElement(doc, "input", {
      type: "number",
      className: "ui-input",
      min: 1,
      max: concurrencyLimit,
      value: draft.max_concurrency,
      disabled: busy,
      "aria-label": "同时识别页数",
    });
    concInput.addEventListener("input", () => {
      draft.max_concurrency = Number(concInput.value) || 1;
      updateDirtyButtons(provider, draft);
    });

    const bodyChildren = [
      buildElement(doc, "div", { className: "ui-field" }, [
        buildElement(doc, "span", { className: "ui-field-label", textContent: "服务地址" }),
        buildElement(doc, "div", { className: "engine-url-row" }, [urlInput, resetUrlBtn]),
        originChanged
          ? buildElement(doc, "div", {
            className: "engine-origin-warning",
            dataset: { role: "origin-warning" },
            textContent: "修改服务来源会清除旧密钥并需重新确认授权。",
          })
          : buildElement(doc, "div", {
            className: "engine-origin-warning",
            dataset: { role: "origin-warning" },
            hidden: true,
            textContent: "修改服务来源会清除旧密钥并需重新确认授权。",
          }),
      ]),
      buildElement(doc, "div", { className: "ui-field" }, [
        buildElement(doc, "span", { className: "ui-field-label", textContent: `同时识别页数（1–${concurrencyLimit}）` }),
        concInput,
        buildElement(doc, "span", {
          className: "ui-field-hint",
          textContent: "数值越大翻页越快，过高可能触发限流。",
        }),
      ]),
    ];

    if (includeScope) {
      bodyChildren.push(buildScopeRadios(provider, draft));
    }

    if (includeDisable) {
      const disableBtn = buildElement(doc, "button", {
        type: "button",
        className: "btn-danger btn-sm",
        disabled: busy,
        textContent: "停用此服务",
      });
      disableBtn.addEventListener("click", () => disableProvider(provider));
      bodyChildren.push(buildElement(doc, "div", { className: "engine-danger-row" }, [disableBtn]));
    }

    const details = buildElement(doc, "details", {
      className: "engine-advanced",
      open: Boolean(draft.advancedOpen || originChanged),
    }, [
      buildElement(doc, "summary", { textContent: "高级选项" }),
      buildElement(doc, "div", { className: "engine-advanced-body" }, bodyChildren),
    ]);
    details.addEventListener("toggle", () => {
      draft.advancedOpen = Boolean(details.open);
    });
    return details;
  }

  function renderPanelDynamicHints(provider, draft) {
    const card = listEl?.querySelector?.(`[data-engine-id="${provider.id}"]`);
    if (!card) return;
    const diff = isOriginChanged(provider, draft);
    const hostEl = card.querySelector?.('[data-role="consent-host"]');
    if (hostEl) hostEl.textContent = safeHost(draft.base_url || provider.default_base_url);
    const warnEl = card.querySelector?.('[data-role="origin-warning"]');
    if (warnEl) warnEl.hidden = !diff;
    const primaryBtn = card.querySelector?.('[data-role="primary-save"]');
    if (primaryBtn) {
      primaryBtn.textContent = diff
        ? "同意并使用新地址"
        : (!isDefaultAvailable(config) ? "同意并设为默认" : "同意并开启");
    }
    updateDirtyButtons(provider, draft);
  }

  function updateDirtyButtons(provider, draft) {
    const card = listEl?.querySelector?.(`[data-engine-id="${provider.id}"]`);
    if (!card) return;
    const dirty = isDraftDirty(provider, draft);
    const originDiff = isOriginChanged(provider, draft);
    const testBtn = card.querySelector?.('[data-role="test-engine"]');
    if (testBtn) {
      testBtn.textContent = dirty ? "保存并测试" : "测试连接";
      testBtn.dataset.dirty = dirty ? "true" : "false";
    }
    const saveBtn = card.querySelector?.('[data-role="manage-save"]');
    if (saveBtn) {
      saveBtn.hidden = !dirty;
      saveBtn.textContent = originDiff ? "同意并使用新地址" : "保存更改";
      saveBtn.className = originDiff ? "btn-primary" : "btn-secondary";
    }
  }

  function renderEnablePanel(provider, draft, originChanged) {
    const panelChildren = [];
    if (provider.requires_api_key) {
      const keyInput = buildElement(doc, "input", {
        type: "password",
        className: "ui-input",
        name: "api_key",
        autocomplete: "new-password",
        placeholder: "粘贴 API 密钥",
        value: draft.api_key,
        disabled: busy,
      });
      keyInput.addEventListener("input", () => {
        draft.api_key = keyInput.value;
        draft.inlineError = "";
        const errEl = listEl?.querySelector?.(`[data-engine-id="${provider.id}"] [data-role="key-error"]`);
        if (errEl) {
          errEl.textContent = "";
          errEl.hidden = true;
        }
      });
      const labelChildren = ["API 密钥"];
      if (provider.key_url) {
        labelChildren.push(buildElement(doc, "a", {
          href: provider.key_url,
          target: "_blank",
          rel: "noopener noreferrer",
          className: "ui-field-hint",
          textContent: "如何获取 ↗",
        }));
      }
      panelChildren.push(buildElement(doc, "div", { className: "ui-field" }, [
        buildElement(doc, "div", { className: "ui-field-label" }, labelChildren),
        keyInput,
        buildElement(doc, "div", {
          className: "ui-field-error",
          dataset: { role: "key-error" },
          hidden: !draft.inlineError,
          textContent: draft.inlineError,
        }),
      ]));
    }

    const host = safeHost(draft.base_url || provider.default_base_url);
    const consentHost = (!isOriginChanged(provider, draft) && provider.host) ? provider.host : host;
    panelChildren.push(buildElement(doc, "dl", { className: "engine-consent" }, [
      buildElement(doc, "div", { className: "engine-consent-row" }, [
        buildElement(doc, "dt", { textContent: "会发送什么" }),
        buildElement(doc, "dd", { textContent: "每次只发送你当前阅读页、上一页与后续 5 页的原页图（不会自动上传整个书架）" }),
      ]),
      buildElement(doc, "div", { className: "engine-consent-row" }, [
        buildElement(doc, "dt", { textContent: "发送到" }),
        buildElement(doc, "dd", { dataset: { role: "consent-host" }, textContent: consentHost }),
      ]),
      buildElement(doc, "div", { className: "engine-consent-row" }, [
        buildElement(doc, "dt", { textContent: provider.id === "oxr-api" ? "数据说明" : "费用与说明" }),
        buildElement(doc, "dd", { textContent: providerCostLine(provider) }),
      ]),
    ]));

    const primaryLabel = originChanged
      ? "同意并使用新地址"
      : (!isDefaultAvailable(config) ? "同意并设为默认" : "同意并开启");
    const enableBtn = buildElement(doc, "button", {
      type: "button",
      className: "btn-primary",
      dataset: { role: "primary-save" },
      disabled: busy,
      textContent: primaryLabel,
    });
    enableBtn.addEventListener("click", () => saveProvider(provider, draft, {
      enabled: true,
      acknowledge_privacy: true,
      makeDefault: !isDefaultAvailable(config),
    }));

    const cancelBtn = buildElement(doc, "button", {
      type: "button",
      className: "btn-ghost",
      disabled: busy,
      textContent: "取消",
    });
    cancelBtn.addEventListener("click", () => {
      expandedId = null;
      resetDraft(provider);
      render();
    });

    panelChildren.push(buildElement(doc, "div", { className: "engine-panel-actions" }, [enableBtn, cancelBtn]));
    panelChildren.push(buildAdvancedSection(provider, draft, originChanged, {
      includeScope: true,
      includeDisable: Boolean(provider.settings?.enabled),
    }));
    return buildElement(doc, "div", { className: "engine-card-panel" }, panelChildren);
  }

  function renderManagePanel(provider, draft, originChanged) {
    const saved = provider.settings || {};
    const panelChildren = [];
    const dirty = isDraftDirty(provider, draft);

    if (provider.requires_api_key) {
      if (!draft.changingKey && saved.has_api_key && !originChanged) {
        const changeKeyBtn = buildElement(doc, "button", {
          type: "button",
          className: "btn-secondary btn-sm",
          disabled: busy,
          textContent: "更换密钥",
        });
        changeKeyBtn.addEventListener("click", () => {
          draft.changingKey = true;
          draft.api_key = "";
          render();
        });
        panelChildren.push(buildElement(doc, "div", { className: "ui-field" }, [
          buildElement(doc, "span", { className: "ui-field-label", textContent: "API 密钥" }),
          buildElement(doc, "div", { className: "engine-key-saved" }, [
            buildElement(doc, "span", {}, [
              "已保存 ",
              buildElement(doc, "code", { textContent: saved.api_key_tail || "••••" }),
            ]),
            changeKeyBtn,
          ]),
        ]));
      } else {
        const keyInput = buildElement(doc, "input", {
          type: "password",
          className: "ui-input",
          name: "api_key",
          autocomplete: "new-password",
          placeholder: originChanged ? "变更来源后需重新输入密钥" : "输入新 API 密钥",
          value: draft.api_key,
          disabled: busy,
        });
        keyInput.addEventListener("input", () => {
          draft.api_key = keyInput.value;
          draft.inlineError = "";
          updateDirtyButtons(provider, draft);
        });
        const keyActions = [];
        if (saved.has_api_key && !originChanged) {
          const cancelKeyBtn = buildElement(doc, "button", {
            type: "button",
            className: "btn-ghost btn-sm",
            disabled: busy,
            textContent: "取消",
          });
          cancelKeyBtn.addEventListener("click", () => {
            draft.changingKey = false;
            draft.api_key = "";
            draft.inlineError = "";
            render();
          });
          keyActions.push(cancelKeyBtn);
        }
        const saveKeyBtn = buildElement(doc, "button", {
          type: "button",
          className: "btn-primary btn-sm",
          disabled: busy,
          textContent: originChanged ? "同意并使用新地址" : "保存密钥",
        });
        saveKeyBtn.addEventListener("click", () => saveProvider(provider, draft, {
          enabled: true,
          acknowledge_privacy: true,
        }));
        keyActions.push(saveKeyBtn);
        panelChildren.push(buildElement(doc, "div", { className: "ui-field" }, [
          buildElement(doc, "span", { className: "ui-field-label", textContent: "API 密钥" }),
          keyInput,
          buildElement(doc, "div", {
            className: "ui-field-error",
            dataset: { role: "key-error" },
            hidden: !draft.inlineError,
            textContent: draft.inlineError,
          }),
          buildElement(doc, "div", { className: "engine-panel-actions" }, keyActions),
        ]));
      }
    }

    const actions = [];
    if (config.default_engine !== provider.id && provider.available) {
      const setDefaultBtn = buildElement(doc, "button", {
        type: "button",
        className: "btn-secondary",
        disabled: busy,
        textContent: "设为新书默认",
      });
      setDefaultBtn.addEventListener("click", () => saveProvider(provider, draft, {
        enabled: true,
        acknowledge_privacy: Boolean(saved.privacy_acknowledged_at || originChanged),
        makeDefault: true,
      }));
      actions.push(setDefaultBtn);
    }

    const testBtn = buildElement(doc, "button", {
      type: "button",
      className: dirty ? "btn-primary" : "btn-secondary",
      dataset: { role: "test-engine", dirty: dirty ? "true" : "false" },
      disabled: busy,
      textContent: dirty ? "保存并测试" : "测试连接",
    });
    testBtn.addEventListener("click", () => testProvider(provider, draft));
    actions.push(testBtn);

    const saveManageBtn = buildElement(doc, "button", {
      type: "button",
      className: originChanged ? "btn-primary" : "btn-secondary",
      dataset: { role: "manage-save" },
      hidden: !dirty,
      disabled: busy,
      textContent: originChanged ? "同意并使用新地址" : "保存更改",
    });
    saveManageBtn.addEventListener("click", () => saveProvider(provider, draft, {
      enabled: true,
      acknowledge_privacy: true,
    }));
    actions.push(saveManageBtn);

    panelChildren.push(buildElement(doc, "div", { className: "engine-panel-actions" }, actions));
    if (provider.test_notice) {
      panelChildren.push(buildElement(doc, "p", {
        className: "engine-test-notice",
        textContent: provider.test_notice,
      }));
    }

    panelChildren.push(buildScopeRadios(provider, draft));
    panelChildren.push(buildAdvancedSection(provider, draft, originChanged, {
      includeScope: false,
      includeDisable: true,
    }));
    return buildElement(doc, "div", { className: "engine-card-panel" }, panelChildren);
  }

  function render() {
    if (!listEl) return;
    if (loading) {
      listEl.replaceChildren(buildElement(doc, "p", {
        className: "ui-field-hint",
        textContent: "正在读取识别服务配置…",
      }));
      return;
    }
    if (loadError) {
      const retryBtn = buildElement(doc, "button", {
        type: "button",
        className: "btn-secondary btn-sm",
        textContent: "重试加载",
      });
      retryBtn.addEventListener("click", () => loadConfig());
      listEl.replaceChildren(buildElement(doc, "div", { className: "engine-dialog-error", role: "alert" }, [
        buildElement(doc, "span", { textContent: loadError }),
        retryBtn,
      ]));
      return;
    }
    if (!config) return;
    const nodes = [];
    for (const [id, label] of Object.entries(config.local_engines || {})) {
      nodes.push(renderLocalCard(id, label));
    }
    for (const provider of sortProviders(config.providers || [])) {
      nodes.push(renderProviderCard(provider));
    }
    listEl.replaceChildren(...nodes);
  }

  async function loadConfig(focusProviderId) {
    loading = true;
    loadError = "";
    setFeedback("");
    render();
    try {
      config = await requestJson("/api/settings");
      if (focusProviderId) {
        expandedId = focusProviderId;
      } else if (!expandedId) {
        const err = sortProviders(config.providers || []).find(p => resolveProviderState(p, config) === "error");
        if (err) expandedId = err.id;
      }
      syncStatus();
    } catch (error) {
      loadError = error.message || "无法加载识别服务配置，请重试。";
    } finally {
      loading = false;
      render();
    }
  }

  async function setLocalDefault(localId) {
    if (busy || !config) return;
    const previousDefault = config.default_engine;
    busy = true;
    render();
    try {
      const result = await requestJson("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider: pickDefaultPayloadProvider(localId),
          default_engine: localId,
        }),
      });
      config = result;
      syncStatus();
      setFeedback(`已将新书默认设为 ${labelForEngine(config, localId)}。`, "ok");
      const other = countOtherBooks(config, localId);
      if (previousDefault !== localId && other.count > 0) showMigrateBanner(localId, other);
      options.onSaved?.(config, {
        provider: localId,
        defaultChanged: previousDefault !== localId,
        previousDefault,
        enabledFirst: false,
        revokedPinnedJobs: result.revoked_pinned_jobs || 0,
      });
    } catch (error) {
      setFeedback(error.message, "error");
    } finally {
      busy = false;
      render();
    }
  }

  async function saveProvider(provider, draft, { enabled = true, acknowledge_privacy = true, makeDefault = false } = {}) {
    if (busy || !config) return null;
    const saved = provider.settings || {};
    const originChanged = isOriginChanged(provider, draft);
    const hasUsableKey = !originChanged && saved.has_api_key;
    if (enabled && provider.requires_api_key && !hasUsableKey && !draft.api_key.trim()) {
      draft.inlineError = "请先填写 API 密钥后再开启服务。";
      render();
      return null;
    }
    const previousDefault = config.default_engine;
    const wasAnyAvailable = isAnyEngineAvailable(config);
    const wasDefaultAvailable = isDefaultAvailable(config);
    const body = {
      provider: provider.id,
      enabled: Boolean(enabled),
      base_url: draft.base_url.trim() || provider.default_base_url,
      max_concurrency: Math.max(1, Number(draft.max_concurrency) || provider.default_concurrency || 1),
      allow_background_p2: Boolean(draft.allow_background_p2),
      acknowledge_privacy: Boolean(acknowledge_privacy),
    };
    if (draft.api_key.trim()) body.api_key = draft.api_key.trim();
    if (makeDefault || (enabled && !wasDefaultAvailable)) {
      body.default_engine = provider.id;
    }
    busy = true;
    draft.inlineError = "";
    render();
    try {
      const result = await requestJson("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      config = result;
      const updated = (config.providers || []).find(p => p.id === provider.id) || provider;
      resetDraft(updated);
      syncStatus();
      const stopped = result.revoked_pinned_jobs || 0;
      const defaultChanged = config.default_engine !== previousDefault;
      const messageParts = [
        enabled ? `${displayProviderName(updated)} 设置已保存。` : `已停用 ${displayProviderName(updated)}。`,
        stopped ? `${stopped} 个手动任务已停止，请在阅读页重新提交。` : "",
      ].filter(Boolean);
      setFeedback(messageParts.join(" "), "ok");
      if (defaultChanged) {
        const other = countOtherBooks(config, config.default_engine);
        if (other.count > 0) showMigrateBanner(config.default_engine, other);
      } else if (!enabled) {
        hideMigrateBanner();
      }
      options.onSaved?.(config, {
        provider: provider.id,
        defaultChanged,
        previousDefault,
        enabledFirst: Boolean(enabled && !wasAnyAvailable && isAnyEngineAvailable(config)),
        revokedPinnedJobs: stopped,
      });
      return updated;
    } catch (error) {
      setFeedback(error.message, "error");
      return null;
    } finally {
      busy = false;
      render();
    }
  }

  async function disableProvider(provider) {
    if (busy || !config) return;
    await saveProvider(provider, ensureDraft(provider), {
      enabled: false,
      acknowledge_privacy: Boolean(provider.settings?.privacy_acknowledged_at),
      makeDefault: false,
    });
  }

  async function testProvider(provider, draft) {
    if (busy || !config) return;
    const dirty = isDraftDirty(provider, draft);
    if (dirty) {
      setFeedback("正在保存并测试连接…", "info");
      const updated = await saveProvider(provider, draft, {
        enabled: true,
        acknowledge_privacy: true,
      });
      if (!updated) return;
    }
    busy = true;
    setFeedback(`正在测试 ${provider.label} 连接…`, "info");
    render();
    try {
      const result = await requestJson("/api/settings/test-engine", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider: provider.id }),
      });
      if (result.ok) {
        setFeedback(result.message || ERROR_MESSAGES.ok, "ok");
      } else {
        setFeedback(formatEngineError(result.reason, result.message), "error");
      }
      await refreshStatus();
    } catch (error) {
      setFeedback(formatEngineError(error.reason, error.message), "error");
    } finally {
      busy = false;
      render();
    }
  }

  async function refreshStatus() {
    try {
      config = await requestJson("/api/settings");
      return syncStatus();
    } catch {
      return null;
    }
  }

  async function open(focusProviderId) {
    hideMigrateBanner();
    if (!dialog.open && dialog.showModal) dialog.showModal();
    else dialog.open = true;
    await loadConfig(focusProviderId);
  }

  function close() {
    if (dialog.close) dialog.close();
    else dialog.open = false;
  }

  for (const btn of dialog.querySelectorAll?.("[data-engine-close]") || []) {
    btn.addEventListener("click", close);
  }
  dialog.addEventListener?.("close", () => {
    for (const d of drafts.values()) d.api_key = "";
    expandedId = null;
    hideMigrateBanner();
  });

  migrateDismissBtn?.addEventListener("click", hideMigrateBanner);
  migrateConfirmBtn?.addEventListener("click", async () => {
    if (!pendingMigrate || busy) return;
    const { targetEngine, docIds } = pendingMigrate;
    busy = true;
    setFeedback("正在同步书架中其他书籍的默认识别服务…", "info");
    try {
      if (options.onMigrate) {
        await options.onMigrate(targetEngine, docIds);
      } else {
        const payload = { target_engine: targetEngine };
        if (docIds.length) payload.doc_ids = docIds;
        await requestJson("/api/docs/engine/migrate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
      }
      hideMigrateBanner();
      setFeedback(`已将书架中其他书籍的后续未转页面切换为 ${labelForEngine(config, targetEngine)}。`, "ok");
      await refreshStatus();
    } catch (error) {
      setFeedback(error.message || "同步失败，请稍后重试。", "error");
    } finally {
      busy = false;
      render();
    }
  });

  const triggers = options.triggers;
  const triggerList = typeof triggers === "string"
    ? [...(doc.querySelectorAll?.(triggers) || [])]
    : triggers
      ? [...triggers]
      : [statusCapsule, doc.querySelector("#open-settings")].filter(Boolean);
  for (const trigger of triggerList) {
    trigger.addEventListener("click", () => open(trigger.dataset?.provider));
  }

  if (options.autoOpenHash && loc?.hash === "#settings") {
    open();
  }

  async function switchDefault(targetEngine) {
    if (busy) return null;
    if (!config) {
      await refreshStatus();
      if (!config) return null;
    }
    const previousDefault = config.default_engine;
    const isLocal = Boolean(config.local_engines && Object.hasOwn(config.local_engines, targetEngine));
    const provider = (config.providers || []).find(p => p.id === targetEngine);
    if (!isLocal && !provider?.available) return null;
    busy = true;
    try {
      const body = {
        provider: pickDefaultPayloadProvider(targetEngine),
        default_engine: targetEngine,
      };
      const result = await requestJson("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      config = result;
      syncStatus();
      const info = {
        provider: targetEngine,
        defaultChanged: config.default_engine !== previousDefault,
        previousDefault,
        enabledFirst: false,
        revokedPinnedJobs: result.revoked_pinned_jobs || 0,
        docEngineSummary: countOtherBooks(config, config.default_engine),
      };
      options.onSaved?.(config, info);
      return info;
    } finally {
      busy = false;
      if (dialog.open) render();
    }
  }

  async function migrateBooks(targetEngine, docIds = []) {
    const payload = { target_engine: targetEngine };
    if (docIds.length) payload.doc_ids = docIds;
    const result = await requestJson("/api/docs/engine/migrate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    await refreshStatus();
    return result;
  }

  const controller = {
    open,
    close,
    refreshStatus,
    switchDefault,
    migrateBooks,
    getConfig: () => config,
    getStatus: () => computeServiceStatus(config),
  };
  activeController = controller;
  return controller;
}

export function openEngineDialog(focusProviderId) {
  return activeController?.open(focusProviderId);
}

function switcherSubtitle(state, { isLocal = false, provider = null } = {}) {
  if (isLocal) {
    if (state === "default") return "当前默认 · 本机运行，页面不外发";
    return "已就绪 · 本机运行 · 点击设为默认";
  }
  const price = provider?.price_label || (provider?.id === "oxr-api" ? "免费" : "");
  if (state === "default") return price ? `当前默认 · ${price}` : "当前默认";
  if (state === "ready") return price ? `已就绪 · ${price} · 点击设为默认` : "已就绪 · 点击设为默认";
  if (state === "error") return "需要检查 · 点击修复设置";
  if (state === "needs_setup") return "待完成设置 · 点击继续";
  if (provider?.id === "oxr-api") return "未开启 · 免费免密钥";
  if (provider?.requires_api_key) return "未配置 · 需 API 密钥";
  return "未开启 · 点击配置";
}

export function initEngineSwitcher(options = {}) {
  const doc = options.document || globalThis.document;
  const trigger = options.trigger || doc.querySelector("#engine-status-capsule");
  const menu = options.menu || doc.querySelector("#engine-switcher-menu");
  const listEl = options.listEl || doc.querySelector("#engine-switcher-list");
  const manageBtn = options.manageBtn || doc.querySelector("#open-settings");
  const migrateBanner = options.migrateBanner || doc.querySelector("#shelf-migrate-banner");
  const migrateText = options.migrateText || doc.querySelector("#shelf-migrate-text");
  const migrateConfirmBtn = options.migrateConfirmBtn || doc.querySelector("#shelf-migrate-confirm");
  const migrateDismissBtn = options.migrateDismissBtn || doc.querySelector("#shelf-migrate-dismiss");
  const engineController = options.engineController;
  if (!trigger || !menu || !engineController) return null;

  let isOpen = false;
  let switching = false;
  let pendingMigrate = null;

  function setOpen(next) {
    isOpen = Boolean(next);
    menu.hidden = !isOpen;
    trigger.setAttribute?.("aria-expanded", isOpen ? "true" : "false");
  }

  function hideMigrateBanner() {
    pendingMigrate = null;
    if (migrateBanner) migrateBanner.hidden = true;
  }

  function showMigrateBanner(targetEngine, summary) {
    if (!migrateBanner || !migrateText || !summary?.count) return;
    pendingMigrate = { targetEngine, docIds: summary.docIds || [] };
    const cfg = engineController.getConfig();
    const targetLabel = labelForEngine(cfg, targetEngine);
    const oldNames = Array.isArray(summary.labels) && summary.labels.length
      ? summary.labels.join("、")
      : "其他识别服务";
    migrateText.textContent =
      `新书默认已设为 ${targetLabel}。书架中有 ${summary.count} 本已读过的书仍在使用 ${oldNames}，` +
      `是否让它们后续未转页面也改用 ${targetLabel}？（已转好的页面不变）`;
    migrateBanner.hidden = false;
  }

  function renderItems(config) {
    if (!listEl || !config) return;
    const nodes = [];
    for (const [id, label] of Object.entries(config.local_engines || {})) {
      const isDefault = config.default_engine === id;
      const state = isDefault ? "default" : "ready";
      const item = buildElement(doc, "button", {
        type: "button",
        className: "ui-menu-item engine-switcher-item",
        role: "menuitemradio",
        "aria-checked": isDefault ? "true" : "false",
        dataset: { engineId: id, state, kind: "local" },
        disabled: switching,
      }, [
        buildElement(doc, "span", { className: "ui-menu-item-label" }, [
          buildElement(doc, "span", { className: "engine-switcher-name", textContent: label }),
          buildElement(doc, "span", {
            className: "ui-menu-item-meta",
            textContent: switcherSubtitle(state, { isLocal: true }),
          }),
        ]),
        isDefault
          ? buildElement(doc, "span", { className: "engine-switcher-check", textContent: "✓" })
          : null,
      ]);
      item.addEventListener("click", () => handleSelect(id, state));
      nodes.push(item);
    }
    for (const provider of sortProviders(config.providers || [])) {
      const state = resolveProviderState(provider, config);
      const isDefault = state === "default";
      const indicator = isDefault
        ? buildElement(doc, "span", { className: "engine-switcher-check", textContent: "✓" })
        : (state === "error"
          ? buildElement(doc, "span", { className: "engine-switcher-warn", textContent: "⚠" })
          : null);
      const item = buildElement(doc, "button", {
        type: "button",
        className: "ui-menu-item engine-switcher-item",
        role: state === "default" || state === "ready" ? "menuitemradio" : "menuitem",
        "aria-checked": state === "default" || state === "ready" ? (isDefault ? "true" : "false") : null,
        dataset: { engineId: provider.id, state, kind: "remote" },
        disabled: switching,
      }, [
        buildElement(doc, "span", { className: "ui-menu-item-label" }, [
          buildElement(doc, "span", { className: "engine-switcher-name", textContent: displayProviderName(provider) }),
          buildElement(doc, "span", {
            className: "ui-menu-item-meta",
            textContent: switcherSubtitle(state, { provider }),
          }),
        ]),
        indicator,
      ]);
      item.addEventListener("click", () => handleSelect(provider.id, state));
      nodes.push(item);
    }
    listEl.replaceChildren(...nodes);
  }

  async function handleSelect(engineId, state) {
    if (switching) return;
    if (state === "default") {
      setOpen(false);
      return;
    }
    if (state === "ready") {
      switching = true;
      renderItems(engineController.getConfig());
      try {
        const info = await engineController.switchDefault(engineId);
        setOpen(false);
        if (info?.defaultChanged && info.docEngineSummary?.count > 0) {
          showMigrateBanner(info.provider, info.docEngineSummary);
        }
        options.onQuickSwitch?.(engineController.getConfig(), info);
      } catch (error) {
        setOpen(false);
        options.onError?.(error);
      } finally {
        switching = false;
      }
      return;
    }
    // disabled / needs_setup / error: open dialog directly expanded on this provider card
    // so privacy disclosures and [同意并开启] are never bypassed.
    setOpen(false);
    await engineController.open(engineId);
  }

  async function open() {
    options.onOpenMenu?.();
    setOpen(true);
    const existing = engineController.getConfig();
    if (existing) {
      renderItems(existing);
    }
    // Refresh in background so statuses stay fresh while keeping opening snappy
    const status = await engineController.refreshStatus();
    if (isOpen && status !== null) {
      renderItems(engineController.getConfig());
    }
  }

  function close({ returnFocus = false } = {}) {
    if (!isOpen) return;
    setOpen(false);
    if (returnFocus) trigger.focus?.();
  }

  trigger.addEventListener("click", (event) => {
    event.stopPropagation?.();
    if (isOpen) close();
    else return open();
  });

  manageBtn?.addEventListener("click", () => {
    close();
    engineController.open();
  });

  migrateDismissBtn?.addEventListener("click", hideMigrateBanner);
  migrateConfirmBtn?.addEventListener("click", async () => {
    if (!pendingMigrate || switching) return;
    const { targetEngine, docIds } = pendingMigrate;
    switching = true;
    try {
      await engineController.migrateBooks(targetEngine, docIds);
      hideMigrateBanner();
      options.onMigrated?.(targetEngine);
    } catch (error) {
      options.onError?.(error);
    } finally {
      switching = false;
    }
  });

  doc.addEventListener?.("click", (event) => {
    if (!isOpen) return;
    const target = event.target;
    if (menu.contains?.(target) || trigger.contains?.(target)) return;
    close();
  });
  doc.addEventListener?.("keydown", (event) => {
    if (event.key === "Escape" && isOpen) {
      close({ returnFocus: true });
    }
  });

  // Wire server-rendered switcher items so clicks before the background refresh still respond.
  for (const ssrBtn of listEl?.querySelectorAll?.(".engine-switcher-item") || []) {
    ssrBtn.addEventListener("click", () => {
      handleSelect(ssrBtn.dataset?.engineId, ssrBtn.dataset?.state);
    });
  }

  return {
    open,
    close,
    render: () => renderItems(engineController.getConfig()),
    isOpen: () => isOpen,
  };
}
