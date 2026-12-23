// Thorough unit & interaction tests for engine_settings.mjs without a browser or network.
import assert from "node:assert/strict";
import {
  computeServiceStatus,
  displayProviderName,
  estimatePagesCost,
  formatEngineError,
  initEngineSettings,
  initEngineSwitcher,
  sortProviders,
  updateStatusCapsule,
} from "../src/readweb/renderer/static/engine_settings.mjs";

// Minimal DOM implementation supporting selectors, dataset, attributes, events, and tree search.
class FakeText {
  constructor(text) {
    this.nodeType = 3;
    this.textContent = String(text);
  }
}

class FakeElement {
  constructor(tag, doc) {
    this.nodeType = 1;
    this.tagName = tag.toUpperCase();
    this.ownerDocument = doc;
    this.attributes = new Map();
    this.dataset = {};
    this.children = [];
    this.listeners = new Map();
    this.className = "";
    this.value = "";
    this.checked = false;
    this.disabled = false;
    this.hidden = false;
    this.open = false;
    this.required = false;
    this._text = "";
  }
  get textContent() {
    if (!this.children.length) return this._text;
    return this.children.map(c => c.textContent).join("");
  }
  set textContent(val) {
    this.children = [];
    this._text = String(val ?? "");
  }
  setAttribute(name, val) {
    this.attributes.set(name, String(val));
    if (name === "id") this.id = String(val);
    if (name === "type") this.type = String(val);
    if (name === "name") this.name = String(val);
    if (name === "class") this.className = String(val);
    if (name.startsWith("data-")) {
      const camel = name.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      this.dataset[camel] = String(val);
    }
  }
  getAttribute(name) {
    if (name === "id" && this.id) return this.id;
    if (name === "type" && this.type) return this.type;
    if (name === "name" && this.name) return this.name;
    if (name.startsWith("data-")) {
      const camel = name.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
      if (this.dataset[camel] !== undefined) return String(this.dataset[camel]);
    }
    return this.attributes.get(name) ?? null;
  }
  appendChild(child) {
    this.children.push(child);
    return child;
  }
  replaceChildren(...nodes) {
    this._text = "";
    this.children = nodes.filter(Boolean);
  }
  addEventListener(name, fn) {
    if (!this.listeners.has(name)) this.listeners.set(name, []);
    this.listeners.get(name).push(fn);
  }
  async dispatch(name, event = {}) {
    for (const fn of this.listeners.get(name) || []) {
      await fn({ target: this, preventDefault() {}, ...event });
    }
  }
  showModal() { this.open = true; }
  close() {
    this.open = false;
    this.dispatch("close");
  }
  matches(selector) {
    const parts = selector.trim().match(/([.#]?[a-zA-Z0-9_-]+|\[[^\]]+\])/g) || [];
    for (const part of parts) {
      if (part.startsWith("#")) {
        if (this.id !== part.slice(1)) return false;
      } else if (part.startsWith(".")) {
        const classes = this.className.split(/\s+/).filter(Boolean);
        if (!classes.includes(part.slice(1))) return false;
      } else if (part.startsWith("[")) {
        const inner = part.slice(1, -1);
        const eq = inner.indexOf("=");
        if (eq === -1) {
          if (this.getAttribute(inner) === null) return false;
        } else {
          const k = inner.slice(0, eq).trim();
          const v = inner.slice(eq + 1).trim().replace(/^["']|["']$/g, "");
          if (this.getAttribute(k) !== v) return false;
        }
      } else if (this.tagName !== part.toUpperCase()) {
        return false;
      }
    }
    return parts.length > 0;
  }
  querySelectorAll(selector) {
    const tokens = selector.trim().split(/\s+/);
    const matchesDesc = (node, idx) => {
      let out = [];
      for (const child of node.children || []) {
        if (child.nodeType !== 1) continue;
        if (child.matches(tokens[idx])) {
          if (idx === tokens.length - 1) out.push(child);
          else out.push(...matchesDesc(child, idx + 1));
        }
        out.push(...matchesDesc(child, idx));
      }
      return out;
    };
    return [...new Set(matchesDesc(this, 0))];
  }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
}

function createHarness() {
  const doc = {
    createElement: (tag) => new FakeElement(tag, doc),
    createTextNode: (text) => new FakeText(text),
    roots: [],
    querySelector(sel) {
      for (const r of this.roots) {
        if (r.matches(sel)) return r;
        const hit = r.querySelector(sel);
        if (hit) return hit;
      }
      return null;
    },
    querySelectorAll(sel) {
      return this.roots.flatMap(r => [
        ...(r.matches(sel) ? [r] : []),
        ...r.querySelectorAll(sel),
      ]);
    },
  };
  const dialog = doc.createElement("dialog");
  dialog.setAttribute("id", "settings");
  const migrateBanner = doc.createElement("div");
  migrateBanner.setAttribute("id", "engine-migrate-banner");
  migrateBanner.hidden = true;
  const migrateText = doc.createElement("p");
  migrateText.setAttribute("id", "engine-migrate-text");
  const migrateConfirm = doc.createElement("button");
  migrateConfirm.setAttribute("id", "engine-migrate-confirm");
  const migrateDismiss = doc.createElement("button");
  migrateDismiss.setAttribute("id", "engine-migrate-dismiss");
  migrateBanner.appendChild(migrateText);
  migrateBanner.appendChild(migrateConfirm);
  migrateBanner.appendChild(migrateDismiss);
  const feedback = doc.createElement("div");
  feedback.setAttribute("id", "engine-dialog-feedback");
  const list = doc.createElement("div");
  list.setAttribute("id", "engine-card-list");
  dialog.appendChild(migrateBanner);
  dialog.appendChild(feedback);
  dialog.appendChild(list);

  const capsule = doc.createElement("button");
  capsule.setAttribute("id", "engine-status-capsule");
  const dot = doc.createElement("span");
  dot.className = "status-dot";
  const label = doc.createElement("span");
  label.className = "status-label";
  capsule.appendChild(dot);
  capsule.appendChild(label);

  doc.roots.push(dialog, capsule);
  return { doc, dialog, list, feedback, capsule, migrateBanner, migrateText, migrateConfirm, migrateDismiss };
}

function makeConfig({
  defaultEngine = "oxr-api",
  localEngines = {},
  oxrEnabled = false,
  dsEnabled = false,
  dsHasKey = false,
  dsError = "",
  reverseOrder = false,
  mismatched = 0,
  docIds = [],
} = {}) {
  const oxr = {
    id: "oxr-api",
    label: "OXR API",
    requires_api_key: false,
    default_base_url: "https://free-oxr.somark.cn/api/parse",
    max_concurrency_limit: 4,
    price_label: "免费",
    price_per_1k_pages: null,
    data_use: "服务方可能将发送的页面用于改进模型",
    summary: "免费免密钥，高峰期可能排队",
    available: oxrEnabled,
    state: oxrEnabled ? (defaultEngine === "oxr-api" ? "default" : "ready") : "disabled",
    settings: {
      enabled: oxrEnabled,
      base_url: "https://free-oxr.somark.cn/api/parse",
      has_api_key: false,
      api_key_tail: "",
      max_concurrency: 2,
      allow_background_p2: false,
      privacy_acknowledged_at: oxrEnabled ? "2026-01-01T00:00:00Z" : null,
    },
  };
  const ds = {
    id: "deepseek-ocr",
    label: "DeepSeek OCR",
    requires_api_key: true,
    default_base_url: "https://api.deepseek.com/v1/ocr",
    max_concurrency_limit: 12,
    price_label: "每千页 ¥1.5",
    price_per_1k_pages: 1.5,
    data_use: "不存入 Files API，不用于对话模型",
    key_url: "https://platform.deepseek.com/api_keys",
    test_notice: "测试连接将发送一张小图，消耗 1 页配额（约 ¥0.0015）。",
    available: dsEnabled && dsHasKey && !dsError,
    error: dsError || undefined,
    state: dsError
      ? "error"
      : (dsEnabled && dsHasKey
        ? (defaultEngine === "deepseek-ocr" ? "default" : "ready")
        : (dsEnabled ? "needs_setup" : "disabled")),
    settings: {
      enabled: dsEnabled,
      base_url: "https://api.deepseek.com/v1/ocr",
      has_api_key: dsHasKey,
      api_key_tail: dsHasKey ? "••••3f2a" : "",
      max_concurrency: 4,
      allow_background_p2: false,
      privacy_acknowledged_at: dsEnabled ? "2026-01-01T00:00:00Z" : null,
    },
  };
  const providers = reverseOrder ? [ds, oxr] : [oxr, ds];
  return {
    default_engine: defaultEngine,
    local_engines: localEngines,
    providers,
    doc_engine_summary: { mismatched, mismatched_labels: mismatched ? ["OXR API"] : [], doc_ids: docIds },
  };
}

// 1. Pure helpers
assert.equal(estimatePagesCost({ price_per_1k_pages: 1.5 }, 10), "约 ¥0.02");
assert.equal(estimatePagesCost({ price_per_1k_pages: 1.5 }, 1), "约 ¥0.0015");
assert.equal(estimatePagesCost({ price_per_1k_pages: null }, 100), null);
assert.equal(formatEngineError("auth_invalid"), "密钥无效或没有权限，请核对后重新填写。");
assert.equal(formatEngineError("insufficient_balance"), "账户余额不足，请充值后再试。");
assert.equal(formatEngineError("rate_limited"), "请求过于频繁或免费服务正在排队，请稍后再试。");
assert.equal(formatEngineError("network_error"), "无法连接到服务地址，请检查网络或自定义地址是否正确。");
assert.equal(formatEngineError("invalid_response"), "服务返回了无法识别的内容，请确认服务地址是否正确。");
assert.equal(formatEngineError("invalid_endpoint"), "服务地址无效或不安全，请检查后重试。");
assert.deepEqual(sortProviders([{ id: "deepseek-ocr" }, { id: "oxr-api" }]).map(p => p.id), ["oxr-api", "deepseek-ocr"]);

// 2. Status capsule computation (Option A beginner-friendly labels)
{
  const h = createHarness();
  const sDisabled = updateStatusCapsule(h.capsule, computeServiceStatus(makeConfig()));
  assert.equal(sDisabled.state, "disabled");
  assert.equal(h.capsule.querySelector(".status-label").textContent, "⚠ 开启识别服务");

  const sOxr = updateStatusCapsule(h.capsule, computeServiceStatus(makeConfig({ oxrEnabled: true })));
  assert.equal(sOxr.state, "default");
  assert.equal(h.capsule.querySelector(".status-label").textContent, "识别服务：免费版");
  assert.equal(displayProviderName({ id: "oxr-api", label: "OXR API" }), "免费云端识别 (OXR)");

  const sDs = updateStatusCapsule(h.capsule, computeServiceStatus(makeConfig({
    defaultEngine: "deepseek-ocr", dsEnabled: true, dsHasKey: true,
  })));
  assert.equal(sDs.state, "default");
  assert.equal(h.capsule.querySelector(".status-label").textContent, "识别服务：DeepSeek");

  const sLocal = updateStatusCapsule(h.capsule, computeServiceStatus(makeConfig({
    defaultEngine: "docling-vlm", localEngines: { "docling-vlm": "Docling VLM" },
  })));
  assert.equal(sLocal.state, "default");
  assert.equal(h.capsule.querySelector(".status-label").textContent, "识别服务：本地 Docling");

  const sErr = updateStatusCapsule(h.capsule, computeServiceStatus(makeConfig({
    defaultEngine: "deepseek-ocr", dsEnabled: true, dsHasKey: true, dsError: "401",
  })));
  assert.equal(sErr.state, "error");
  assert.equal(h.capsule.querySelector(".status-label").textContent, "⚠ 识别服务异常");

  // Capsule with separate .status-prefix hides prefix on warnings
  const prefEl = h.doc.createElement("span");
  prefEl.className = "status-prefix";
  h.capsule.appendChild(prefEl);
  updateStatusCapsule(h.capsule, computeServiceStatus(makeConfig({ oxrEnabled: true })));
  assert.equal(prefEl.textContent, "识别服务：");
  assert.equal(prefEl.hidden, false);
  assert.equal(h.capsule.querySelector(".status-label").textContent, "免费版");
  updateStatusCapsule(h.capsule, computeServiceStatus(makeConfig()));
  assert.equal(prefEl.hidden, true);
  assert.equal(h.capsule.querySelector(".status-label").textContent, "⚠ 开启识别服务");
}

// 3. Card order (local -> OXR -> DeepSeek), non-collapsible OXR warning, and one-step [同意并设为默认]
{
  const h = createHarness();
  const calls = [];
  let state = makeConfig({
    localEngines: { "docling-vlm": "Docling VLM" },
    reverseOrder: true,
    oxrEnabled: false,
    dsEnabled: false,
  });
  const ctrl = initEngineSettings({
    document: h.doc,
    dialog: h.dialog,
    statusCapsule: h.capsule,
    fetchImpl: async (url, init) => {
      calls.push({ url, body: init?.body ? JSON.parse(init.body) : null });
      if (url === "/api/settings" && init?.method === "POST") {
        state = makeConfig({
          localEngines: { "docling-vlm": "Docling VLM" },
          defaultEngine: "oxr-api",
          oxrEnabled: true,
        });
      }
      return { ok: true, status: 200, json: async () => state };
    },
  });
  await ctrl.open();
  const cards = h.list.querySelectorAll(".engine-card");
  assert.deepEqual(cards.map(c => c.dataset.engineId), ["docling-vlm", "oxr-api", "deepseek-ocr"]);
  const oxrCard = cards[1];
  const warning = oxrCard.querySelector(".engine-card-warning");
  assert.ok(warning, "OXR card must show non-collapsible data-use warning on front");
  assert.match(warning.textContent, /改进模型/);

  // Expand OXR card (current default is oxr-api, which is disabled -> button offers [同意并设为默认])
  // Summary must not duplicate price_label when provider.summary is already populated.
  assert.equal(h.list.querySelector('[data-engine-id="oxr-api"] .engine-card-name').textContent, "免费云端识别 (OXR)");
  assert.equal(oxrCard.querySelector(".engine-card-summary").textContent, "免费免密钥，高峰期可能排队");
  const oxrToggle = oxrCard.querySelector("button");
  await oxrToggle.dispatch("click");
  // Expanded toggle button drops to btn-ghost so primary CTA remains unique.
  const expandedOxrToggle = h.list.querySelector('[data-engine-id="oxr-api"] button');
  assert.equal(expandedOxrToggle.textContent, "收起");
  assert.equal(expandedOxrToggle.className, "btn-ghost btn-sm");
  const primarySave = h.list.querySelector('[data-role="primary-save"]');
  assert.ok(primarySave);
  assert.equal(primarySave.textContent, "同意并设为默认");
  await primarySave.dispatch("click");
  const postCall = calls.find(c => c.body !== null);
  assert.equal(postCall.body.provider, "oxr-api");
  assert.equal(postCall.body.enabled, true);
  assert.equal(postCall.body.acknowledge_privacy, true);
  assert.equal(postCall.body.default_engine, "oxr-api");

  // Once OXR is enabled and default, enabling DeepSeek should show [同意并开启] and keep OXR as default
  await h.list.querySelector('[data-engine-id="deepseek-ocr"] button').dispatch("click");
  const dsPrimary = h.list.querySelector('[data-engine-id="deepseek-ocr"] [data-role="primary-save"]');
  assert.equal(dsPrimary.textContent, "同意并开启");
}

// 4. First enable with NO engines at all -> button reads [同意并设为默认] and sets default_engine
{
  const h = createHarness();
  let submitted = null;
  let savedInfo = null;
  let state = makeConfig();
  const ctrl = initEngineSettings({
    document: h.doc,
    dialog: h.dialog,
    statusCapsule: h.capsule,
    onSaved(_cfg, info) { savedInfo = info; },
    fetchImpl: async (url, init) => {
      if (init?.method === "POST") {
        submitted = JSON.parse(init.body);
        state = makeConfig({ defaultEngine: submitted.default_engine, oxrEnabled: true });
      }
      return { ok: true, status: 200, json: async () => state };
    },
  });
  await ctrl.open();
  await h.list.querySelector('[data-engine-id="oxr-api"] button').dispatch("click");
  const enableBtn = h.list.querySelector('[data-role="primary-save"]');
  assert.equal(enableBtn.textContent, "同意并设为默认");
  await enableBtn.dispatch("click");
  assert.equal(submitted.default_engine, "oxr-api");
  assert.equal(submitted.enabled, true);
  assert.equal(savedInfo.enabledFirst, true);
}

// 5. Manage view: saved key state, dirty [保存并测试], error mapping, and origin-change warning
{
  const h = createHarness();
  const calls = [];
  let state = makeConfig({
    defaultEngine: "deepseek-ocr",
    dsEnabled: true,
    dsHasKey: true,
  });
  const ctrl = initEngineSettings({
    document: h.doc,
    dialog: h.dialog,
    statusCapsule: h.capsule,
    fetchImpl: async (url, init) => {
      const body = init?.body ? JSON.parse(init.body) : null;
      calls.push({ url, method: init?.method || "GET", body });
      if (url === "/api/settings" && init?.method === "POST") {
        state = makeConfig({ defaultEngine: "deepseek-ocr", dsEnabled: true, dsHasKey: true });
        return { ok: true, status: 200, json: async () => state };
      }
      if (url === "/api/settings/test-engine") {
        return { ok: true, status: 200, json: async () => ({ ok: false, reason: "auth_invalid", message: "HTTP 401" }) };
      }
      return { ok: true, status: 200, json: async () => state };
    },
  });
  await ctrl.open("deepseek-ocr");
  const keySaved = h.list.querySelector(".engine-key-saved");
  assert.ok(keySaved, "Saved key row must be shown in manage view");
  assert.match(keySaved.textContent, /已保存/);
  assert.match(keySaved.textContent, /3f2a/);

  const testBtn = h.list.querySelector('[data-role="test-engine"]');
  assert.equal(testBtn.disabled, false);
  assert.equal(testBtn.textContent, "测试连接");

  // Click [更换密钥], type new key, verify button switches to [保存并测试] (NOT disabled!)
  const changeKeyBtn = keySaved.querySelector("button");
  await changeKeyBtn.dispatch("click");
  const keyInput = h.list.querySelector('input[name="api_key"]');
  keyInput.value = "sk-new-secret";
  await keyInput.dispatch("input");

  const dirtyTestBtn = h.list.querySelector('[data-role="test-engine"]');
  assert.equal(dirtyTestBtn.disabled, false);
  assert.equal(dirtyTestBtn.textContent, "保存并测试");

  await dirtyTestBtn.dispatch("click");
  const saveCall = calls.find(c => c.url === "/api/settings" && c.method === "POST");
  const testCall = calls.find(c => c.url === "/api/settings/test-engine");
  assert.ok(saveCall && saveCall.body.api_key === "sk-new-secret", "Dirty save-and-test must save first");
  assert.ok(testCall && testCall.body.provider === "deepseek-ocr", "Dirty save-and-test must test after save");
  assert.equal(h.feedback.textContent, "密钥无效或没有权限，请核对后重新填写。");
  assert.equal(h.feedback.dataset.tone, "error");

  // Change base_url origin -> warning shown and primary button becomes [同意并使用新地址]
  const urlInput = h.list.querySelector('input[type="url"]');
  urlInput.value = "https://custom.ocr.example/v1/ocr";
  await urlInput.dispatch("input");
  const originWarn = h.list.querySelector('[data-role="origin-warning"]');
  assert.equal(originWarn.hidden, false);
  assert.equal(h.list.querySelector('[data-role="manage-save"]').textContent, "同意并使用新地址");
}

// 6. openSettings() finally unlock & retry on /api/settings failure
{
  const h = createHarness();
  let failFirst = true;
  const ctrl = initEngineSettings({
    document: h.doc,
    dialog: h.dialog,
    statusCapsule: h.capsule,
    fetchImpl: async () => {
      if (failFirst) {
        failFirst = false;
        throw new Error("网络断开");
      }
      return { ok: true, status: 200, json: async () => makeConfig({ oxrEnabled: true }) };
    },
  });
  await ctrl.open();
  const errBox = h.list.querySelector(".engine-dialog-error");
  assert.ok(errBox, "Error box with retry must render when load fails");
  const retryBtn = errBox.querySelector("button");
  await retryBtn.dispatch("click");
  assert.equal(h.list.querySelector(".engine-dialog-error"), null);
  assert.equal(h.list.querySelectorAll(".engine-card").length, 2);
}

// 7. Gentle sync-existing-books migration banner on default switch
{
  const h = createHarness();
  let migratePayload = null;
  let state = makeConfig({ defaultEngine: "oxr-api", oxrEnabled: true, dsEnabled: true, dsHasKey: true });
  const ctrl = initEngineSettings({
    document: h.doc,
    dialog: h.dialog,
    statusCapsule: h.capsule,
    fetchImpl: async (url, init) => {
      if (url === "/api/settings" && init?.method === "POST") {
        state = makeConfig({
          defaultEngine: "deepseek-ocr",
          oxrEnabled: true,
          dsEnabled: true,
          dsHasKey: true,
          mismatched: 3,
          docIds: ["aaa111222333", "bbb111222333", "ccc111222333"],
        });
        return { ok: true, status: 200, json: async () => state };
      }
      if (url === "/api/docs/engine/migrate") {
        migratePayload = JSON.parse(init.body);
        return { ok: true, status: 200, json: async () => ({ count: 3 }) };
      }
      return { ok: true, status: 200, json: async () => state };
    },
  });
  await ctrl.open("deepseek-ocr");
  const setDefaultBtn = h.list.querySelectorAll("button").find(b => b.textContent === "设为新书默认");
  assert.ok(setDefaultBtn);
  await setDefaultBtn.dispatch("click");
  assert.equal(h.migrateBanner.hidden, false);
  assert.match(h.migrateText.textContent, /3 本/);
  await h.migrateConfirm.dispatch("click");
  assert.deepEqual(migratePayload, {
    target_engine: "deepseek-ocr",
    doc_ids: ["aaa111222333", "bbb111222333", "ccc111222333"],
  });
  assert.equal(h.migrateBanner.hidden, true);
}

// 8. Quick-switcher dropdown (Interaction 1): instant switch, migrate banner, expanded dialog for disabled/error
{
  const h = createHarness();
  const menu = h.doc.createElement("div");
  menu.setAttribute("id", "engine-switcher-menu");
  menu.hidden = true;
  const listEl = h.doc.createElement("div");
  listEl.setAttribute("id", "engine-switcher-list");
  const manageBtn = h.doc.createElement("button");
  manageBtn.setAttribute("id", "open-settings");
  menu.appendChild(listEl);
  menu.appendChild(manageBtn);

  const shelfMigrate = h.doc.createElement("div");
  shelfMigrate.setAttribute("id", "shelf-migrate-banner");
  shelfMigrate.hidden = true;
  const shelfMigrateText = h.doc.createElement("p");
  shelfMigrateText.setAttribute("id", "shelf-migrate-text");
  const shelfMigrateConfirm = h.doc.createElement("button");
  shelfMigrateConfirm.setAttribute("id", "shelf-migrate-confirm");
  const shelfMigrateDismiss = h.doc.createElement("button");
  shelfMigrateDismiss.setAttribute("id", "shelf-migrate-dismiss");
  shelfMigrate.appendChild(shelfMigrateText);
  shelfMigrate.appendChild(shelfMigrateConfirm);
  shelfMigrate.appendChild(shelfMigrateDismiss);
  h.doc.roots.push(menu, shelfMigrate);

  let state = makeConfig({ defaultEngine: "oxr-api", oxrEnabled: true, dsEnabled: true, dsHasKey: true });
  let switchedBody = null;
  let migrateBody = null;
  let openedOtherClosed = 0;

  const engineController = initEngineSettings({
    document: h.doc,
    dialog: h.dialog,
    statusCapsule: h.capsule,
    triggers: [],
    fetchImpl: async (url, init) => {
      if (url === "/api/settings" && init?.method === "POST") {
        switchedBody = JSON.parse(init.body);
        state = makeConfig({
          defaultEngine: switchedBody.default_engine,
          oxrEnabled: true,
          dsEnabled: true,
          dsHasKey: true,
          mismatched: 2,
          docIds: ["aaa111222333", "bbb111222333"],
        });
        return { ok: true, status: 200, json: async () => state };
      }
      if (url === "/api/docs/engine/migrate") {
        migrateBody = JSON.parse(init.body);
        return { ok: true, status: 200, json: async () => ({ count: 2 }) };
      }
      return { ok: true, status: 200, json: async () => state };
    },
  });
  const switcher = initEngineSwitcher({
    document: h.doc,
    trigger: h.capsule,
    menu,
    listEl,
    manageBtn,
    migrateBanner: shelfMigrate,
    migrateText: shelfMigrateText,
    migrateConfirmBtn: shelfMigrateConfirm,
    migrateDismissBtn: shelfMigrateDismiss,
    engineController,
    onOpenMenu() { openedOtherClosed += 1; },
  });

  // Open dropdown -> closes other menu & renders OXR with human name
  await h.capsule.dispatch("click");
  assert.equal(menu.hidden, false);
  assert.equal(openedOtherClosed, 1);
  assert.equal(h.capsule.getAttribute("aria-expanded"), "true");
  const oxrItem = listEl.querySelector('[data-engine-id="oxr-api"]');
  assert.match(oxrItem.textContent, /免费云端识别 \(OXR\)/);
  assert.equal(oxrItem.dataset.state, "default");

  // Ready non-default DeepSeek -> one-click switch updates capsule and shows inline migrate banner
  const dsItem = listEl.querySelector('[data-engine-id="deepseek-ocr"]');
  assert.equal(dsItem.dataset.state, "ready");
  await dsItem.dispatch("click");
  assert.equal(switchedBody.default_engine, "deepseek-ocr");
  assert.equal(menu.hidden, true);
  assert.equal(h.capsule.querySelector(".status-label").textContent, "识别服务：DeepSeek");
  assert.equal(shelfMigrate.hidden, false);
  assert.match(shelfMigrateText.textContent, /2 本/);
  await shelfMigrateConfirm.dispatch("click");
  assert.deepEqual(migrateBody, {
    target_engine: "deepseek-ocr",
    doc_ids: ["aaa111222333", "bbb111222333"],
  });
  assert.equal(shelfMigrate.hidden, true);

  // Disabled provider -> opens #settings expanded on that card (does NOT bypass consent!)
  state = makeConfig({ defaultEngine: "oxr-api", oxrEnabled: true, dsEnabled: false, dsHasKey: false });
  await switcher.open();
  const disabledDs = listEl.querySelector('[data-engine-id="deepseek-ocr"]');
  assert.equal(disabledDs.dataset.state, "disabled");
  assert.match(disabledDs.textContent, /未配置/);
  await disabledDs.dispatch("click");
  assert.equal(menu.hidden, true);
  assert.equal(h.dialog.open, true);
  assert.equal(h.list.querySelector('[data-engine-id="deepseek-ocr"]').dataset.expanded, "true");
  h.dialog.close();

  // Error provider -> opens #settings expanded on that card
  state = makeConfig({ defaultEngine: "oxr-api", oxrEnabled: true, dsEnabled: true, dsHasKey: true, dsError: "401" });
  await switcher.open();
  const errDs = listEl.querySelector('[data-engine-id="deepseek-ocr"]');
  assert.equal(errDs.dataset.state, "error");
  await errDs.dispatch("click");
  assert.equal(h.dialog.open, true);
  assert.equal(h.list.querySelector('[data-engine-id="deepseek-ocr"]').dataset.expanded, "true");
  h.dialog.close();

  // Escape closes dropdown; manageBtn opens #settings
  await switcher.open();
  assert.equal(menu.hidden, false);
  await h.doc.roots[0].dispatch?.("keydown"); // noop
  switcher.close();
  assert.equal(menu.hidden, true);
  await switcher.open();
  await manageBtn.dispatch("click");
  assert.equal(menu.hidden, true);
  assert.equal(h.dialog.open, true);
}

console.log("workbench_settings.mjs: all 8 suites passed");
