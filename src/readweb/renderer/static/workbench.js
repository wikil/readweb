async function json(url, options) {
  const response = await fetch(url, options);
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "请求失败");
  return result;
}

const post = (url, body) => json(url, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

const login = document.querySelector("#login-form");
login?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const status = document.querySelector("#login-status");
  try {
    await post("/login", { token: new FormData(login).get("token") });
    location.replace("/");
  } catch (error) {
    status.textContent = error.message;
  }
});

const zone = document.querySelector("#upload-zone");
if (zone) {
  const input = zone.querySelector("input");
  const status = document.querySelector("#upload-status");
  let uploading = false;
  async function upload(file) {
    if (!file || uploading) return;
    uploading = true;
    status.textContent = "正在导入 PDF…";
    try {
      const result = await json("/api/docs", {
        method: "POST",
        headers: { "Content-Type": "application/pdf", "X-Filename": encodeURIComponent(file.name) },
        body: file,
      });
      location.assign(result.url);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      input.value = "";
      uploading = false;
    }
  }
  input.addEventListener("change", () => upload(input.files[0]));
  for (const type of ["dragenter", "dragover", "dragleave", "drop"]) {
    zone.addEventListener(type, (event) => {
      event.preventDefault();
      zone.classList.toggle("dragging", type === "dragenter" || type === "dragover");
      if (type === "drop") upload(event.dataTransfer.files[0]);
    });
  }

  for (const field of document.querySelectorAll(".notes-import input")) {
    field.onchange = async () => {
      try {
        const { importAnnotations } = await import("./annotation_import.mjs");
        status.textContent = await importAnnotations(field.dataset.doc, field.files[0]) || "";
      } catch (error) {
        status.textContent = error.message;
      } finally { field.value = ""; }
    };
  }

  const warning = document.querySelector("#delete-dialog");
  for (const button of document.querySelectorAll(".delete-book")) {
    button.addEventListener("click", async () => {
      const url = "/api/docs/" + button.dataset.doc;
      try {
        const { total } = await json(url + "/annotations");
        if (warning.open) return;
        warning.querySelector("strong").textContent = button.closest("li").querySelector("h2").textContent;
        warning.querySelector("p").textContent = total
          ? "该书包含 " + total + " 条高亮/笔记，删除后不可恢复"
          : "删除此文档及其本地解析结果？";
        const link = warning.querySelector("a");
        link.hidden = !total;
        link.href = url + "/annotations/export?format=markdown";
        warning.returnValue = "";
        warning.onclose = async () => {
          if (warning.returnValue !== "delete") return;
          try {
            await json(url, { method: "DELETE" });
            button.closest("li").remove();
          } catch (error) { status.textContent = error.message; }
        };
        warning.showModal();
      } catch (error) { status.textContent = error.message; }
    });
  }

  const dialog = document.querySelector("#settings");
  const form = document.querySelector("#engine-settings");
  const fields = form.elements;
  const settingsStatus = document.querySelector("#settings-status");
  const testButton = document.querySelector("#test-engine");
  let config;
  const selected = () => config.providers.find(p => p.id === fields.provider.value);

  function busy(value) {
    for (const field of fields) field.disabled = value;
  }

  function refresh() {
    const provider = selected();
    const saved = provider.settings;
    const required = provider.requires_api_key;
    let moved = true;
    try {
      moved = new URL(saved.base_url).origin !== new URL(fields.base_url.value).origin;
    } catch { /* The URL field validates partial input on save. */ }
    const hasKey = !moved && saved.has_api_key;
    fields.api_key.placeholder = hasKey ? saved.api_key_tail : required ? "启用时必填" : "可选";
    fields.api_key.required = required && !hasKey && fields.enabled.checked && !moved;
    const ready = fields.enabled.checked && fields.acknowledge_privacy.checked &&
      (!required || hasKey || fields.api_key.value.trim()) && (!moved || fields.api_key.value.trim());
    const current = fields.default_engine.value || config.default_engine;
    const choices = new Map(Object.entries(config.local_engines));
    for (const p of config.providers) {
      if (p.id === provider.id ? ready : p.available) choices.set(p.id, p.label);
    }
    const fallback = config.providers.find(p => p.id === config.default_engine);
    fields.default_engine.replaceChildren();
    if (!choices.has(config.default_engine)) {
      const option = new Option((fallback?.label || config.default_engine) + "（暂不可用）", config.default_engine);
      option.disabled = true;
      fields.default_engine.add(option);
    }
    for (const [id, label] of choices) fields.default_engine.add(new Option(label, id));
    // When a new user's first provider becomes usable, show the same
    // selection that saving will submit. Preserve any available choice.
    const preferred = ready && !choices.has(config.default_engine) ? provider.id : config.default_engine;
    fields.default_engine.value = choices.has(current) ? current : preferred;
    testButton.disabled = Boolean(fields.api_key.value) || saved.base_url !== fields.base_url.value ||
      (required && !saved.has_api_key);
  }

  function fill() {
    const provider = selected();
    const value = provider.settings;
    fields.enabled.checked = value.enabled;
    fields.base_url.value = value.base_url;
    fields.base_url.placeholder = provider.default_base_url;
    fields.api_key.value = "";
    fields.max_concurrency.max = provider.max_concurrency_limit;
    fields.max_concurrency.value = value.max_concurrency;
    fields.allow_background_p2.checked = value.allow_background_p2;
    fields.acknowledge_privacy.checked = Boolean(value.privacy_acknowledged_at);
    document.querySelector("#provider-privacy").textContent = provider.privacy_summary;
    document.querySelector("#key-hint").textContent = provider.requires_api_key ? "启用时必填" : "可选";
    document.querySelector("#test-notice").textContent = provider.test_notice;
    settingsStatus.textContent = "";
    refresh();
  }

  async function openSettings() {
    if (!dialog.open) dialog.showModal();
    busy(true);
    try {
      config = await json("/api/settings");
      fields.provider.replaceChildren(...config.providers.map(p => new Option(p.label, p.id)));
      if (config.providers.some(p => p.id === config.default_engine)) fields.provider.value = config.default_engine;
      fields.default_engine.replaceChildren();
      busy(false);
      fill();
    } catch (error) {
      settingsStatus.textContent = error.message;
    }
  }
  document.querySelector("#open-settings").addEventListener("click", openSettings);
  if (location.hash === "#settings") openSettings();
  fields.provider.addEventListener("change", fill);
  fields.base_url.addEventListener("input", () => {
    fields.acknowledge_privacy.checked = false;
    fields.api_key.value = "";
    settingsStatus.textContent = "变更服务来源会清除旧密钥和隐私授权。请核对地址并重新确认。";
  });
  form.addEventListener("input", event => {
    if (event.target !== fields.provider && event.target !== fields.default_engine) refresh();
  });
  dialog.addEventListener("close", () => { fields.api_key.value = ""; });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const body = {
      provider: fields.provider.value,
      default_engine: fields.default_engine.value,
      enabled: fields.enabled.checked,
      base_url: fields.base_url.value,
      max_concurrency: Number(fields.max_concurrency.value),
      allow_background_p2: fields.allow_background_p2.checked,
      acknowledge_privacy: fields.acknowledge_privacy.checked,
    };
    if (fields.api_key.value) body.api_key = fields.api_key.value;
    busy(true);
    try {
      config = await post("/api/settings", body);
      fill();
      const value = selected().settings;
      const stopped = config.revoked_pinned_jobs;
      settingsStatus.textContent = [
        "设置已保存。",
        value.enabled && !value.privacy_acknowledged_at ? "请确认新地址的隐私设置后再次保存。" : "",
        stopped ? `${stopped} 个手动解析任务已停止。请在阅读页重新提交。` : "",
      ].join("");
    } catch (error) {
      settingsStatus.textContent = error.message;
    } finally {
      busy(false);
      refresh();
    }
  });
  testButton.addEventListener("click", async () => {
    busy(true);
    settingsStatus.textContent = "正在测试已保存的服务地址…";
    try {
      const result = await post("/api/settings/test-engine", {provider: fields.provider.value});
      settingsStatus.textContent = result.message;
    } catch (error) {
      settingsStatus.textContent = error.message;
    } finally {
      busy(false);
      refresh();
    }
  });
}
